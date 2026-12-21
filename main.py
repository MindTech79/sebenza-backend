import os
import math
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import List, Optional

import firebase_admin
from firebase_admin import credentials, firestore, auth as firebase_auth
from fastapi import FastAPI, HTTPException, BackgroundTasks, Query, Depends, status, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field, field_validator
from dotenv import load_dotenv
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from fastapi_idempotency_key import IdempotencyMiddleware, MemoryBackend

load_dotenv()

# --- Firebase Initialization (mindflow-ai-education) ---
if not firebase_admin._apps:
    cred_path = os.getenv("FIREBASE_SERVICE_ACCOUNT_PATH", "serviceAccountKey.json")
    project_id = os.getenv("FIREBASE_PROJECT_ID", "mindflow-ai-education")
    if os.path.exists(cred_path):
        cred = credentials.Certificate(cred_path)
        firebase_admin.initialize_app(cred, {"projectId": project_id})
    else:
        firebase_admin.initialize_app(options={"projectId": project_id})

db = firestore.client()

app = FastAPI(title="Sebenza API", version="1.1.0")

# --- Rate Limiting ---
limiter = Limiter(key_func=get_remote_address, default_limits=["200/hour"])
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# --- Idempotency ---
idempotency_backend = MemoryBackend()

# --- CORS ---
ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "ALLOWED_ORIGINS",
        "https://sebenza-app.onrender.com,https://mindflow-ai-education.web.app,https://mindflow-ai-education.firebaseapp.com",
    ).split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
)

app.add_middleware(
    IdempotencyMiddleware,
    backend=idempotency_backend,
    header_name="Idempotency-Key",
    default_ttl=86400,
    enforce_methods=("POST", "PATCH"),
)

COMMISSION_RATE = 0.10

# --- Admin notification recipients ---
ADMIN_NOTIFY_EMAILS = [
    "salaryplantec@gmail.com",
    "mindtech.industriesai@gmail.com",
]
ADMIN_NOTIFY_EMAIL = ADMIN_NOTIFY_EMAILS[0]

# --- Auth ---
security = HTTPBearer(auto_error=False)


async def require_admin(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> dict:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication token",
        )
    try:
        decoded = firebase_auth.verify_id_token(credentials.credentials)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )
    if not decoded.get("admin", False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required",
        )
    return decoded


async def require_admin_optional(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> Optional[dict]:
    if credentials is None or not credentials.credentials:
        return None
    try:
        decoded = firebase_auth.verify_id_token(credentials.credentials)
    except Exception:
        return None
    if not decoded.get("admin", False):
        return None
    return decoded


# --- Helpers ---
def _validate_https_url(v: Optional[str]) -> Optional[str]:
    if not v:
        return v
    v = v.strip()
    if not v:
        return ""
    if not v.startswith(("https://", "http://")):
        raise ValueError("URL must start with https:// or http://")
    return v


def _is_honeypot_filled(website: Optional[str]) -> bool:
    return bool(website and website.strip())


# --- Pydantic Models ---
class ProviderRegistration(BaseModel):
    fullName: str = Field(..., min_length=2, max_length=100)
    businessName: Optional[str] = Field("", max_length=120)
    phone: str = Field(..., min_length=7, max_length=20, pattern=r"^[0-9+\-\s()]+$")
    whatsapp: Optional[str] = Field("", max_length=20, pattern=r"^[0-9+\-\s()]*$")
    socialUrl: Optional[str] = Field("", max_length=300)
    group: str = Field("Home & Trade", max_length=50)
    categories: List[str] = Field(..., min_length=1, max_length=20)
    suburb: str = Field(..., min_length=2, max_length=100)
    city: str = Field("Johannesburg", max_length=100)
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)
    startingPriceZar: float = Field(0, ge=0, le=1_000_000)
    bio: Optional[str] = Field("", max_length=1000)
    onCallNow: bool = False
    popiaConsent: bool = Field(True)
    sourceTag: Optional[str] = Field("direct", max_length=40)
    website: Optional[str] = Field("", max_length=200)

    @field_validator("socialUrl")
    @classmethod
    def validate_social_url(cls, v):
        return _validate_https_url(v)


class QuoteRequest(BaseModel):
    providerId: str = Field(..., min_length=1, max_length=128)
    categoryId: Optional[str] = Field(None, max_length=100)
    customerName: str = Field(..., min_length=2, max_length=100)
    customerPhone: str = Field(..., min_length=7, max_length=20, pattern=r"^[0-9+\-\s()]+$")
    jobDescription: Optional[str] = Field("", max_length=1000)
    customerLat: Optional[float] = Field(None, ge=-90, le=90)
    customerLng: Optional[float] = Field(None, ge=-180, le=180)
    estimatedAmountZar: float = Field(0, ge=0, le=1_000_000)
    website: Optional[str] = Field("", max_length=200)


class AdPlacementCreate(BaseModel):
    advertiserName: str = Field(..., min_length=2, max_length=120)
    title: str = Field(..., min_length=2, max_length=150)
    offerText: str = Field(..., min_length=2, max_length=500)
    logoUrl: Optional[str] = Field("", max_length=500)
    ctaText: str = Field("Claim Offer", max_length=50)
    ctaUrl: Optional[str] = Field("", max_length=500)
    whatsapp: Optional[str] = Field("", max_length=20, pattern=r"^[0-9+\-\s()]*$")
    targetCategories: List[str] = Field(default_factory=list, max_length=20)
    suburb: str = Field("All", max_length=100)
    lat: Optional[float] = Field(None, ge=-90, le=90)
    lng: Optional[float] = Field(None, ge=-180, le=180)
    radiusKm: float = Field(25.0, gt=0, le=500)
    placementType: str = Field("native_card", pattern=r"^(banner|native_card|boosted_pin)$")
    popiaConsent: bool = Field(True)
    website: Optional[str] = Field("", max_length=200)

    @field_validator("logoUrl")
    @classmethod
    def validate_logo_url(cls, v):
        return _validate_https_url(v)

    @field_validator("ctaUrl")
    @classmethod
    def validate_cta_url(cls, v):
        return _validate_https_url(v)


class AdSubmissionCreate(AdPlacementCreate):
    pass


# --- Helpers ---
def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def send_email_notification(subject: str, body: str):
    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER")
    smtp_pass = os.getenv("SMTP_PASS")

    if not smtp_user or not smtp_pass:
        print(f"[EMAIL SKIPPED] {subject}")
        return

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_user
    msg["To"] = ", ".join(ADMIN_NOTIFY_EMAILS)
    msg.set_content(body)

    try:
        with smtplib.SMTP(smtp_host, smtp_port) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    except Exception as exc:
        print(f"[EMAIL ERROR] Failed to notify {ADMIN_NOTIFY_EMAILS}: {exc}")


def send_registration_email(provider_id: str, data: dict):
    maps_link = f"https://www.openstreetmap.org/?mlat={data['lat']}&mlon={data['lng']}#map=16/{data['lat']}/{data['lng']}"
    subject = f"New Sebenza Provider Registration: {data.get('businessName') or data['fullName']} ({data['suburb']})"
    body = f"""New Skill Provider Registration on Sebenza

Provider ID: {provider_id}
Full Name: {data['fullName']}
Business Name: {data.get('businessName') or 'N/A'}
Phone: {data['phone']}
WhatsApp: {data.get('whatsapp') or data['phone']}
Social / Facebook Link: {data.get('socialUrl') or 'Not provided'}
Source Tag: {data.get('sourceTag') or 'direct'}
POPIA Consent: {data.get('popiaConsent', False)}

Group: {data['group']}
Skills / Categories: {', '.join(data['categories'])}
Starting Rate: R{data['startingPriceZar']}
On-Call Available Now: {'Yes' if data.get('onCallNow') else 'No'}

Area / Suburb: {data['suburb']}, {data['city']}
Pinned Coordinates: {data['lat']}, {data['lng']}
Map Pin Link: {maps_link}

Bio / Notes:
{data.get('bio') or 'None'}

Status: Pending ID Verification (verified = False)
"""
    send_email_notification(subject, body)


def send_ad_submission_email(sub_id: str, data: dict):
    subject = f"New Sebenza Advert Submission (Pending Review): {data['title']} — {data['advertiserName']}"
    body = f"""New Advert Submission on Sebenza (Pending Admin Approval)

Submission ID: {sub_id}
Advertiser: {data['advertiserName']}
Headline: {data['title']}
Offer: {data['offerText']}
WhatsApp: {data.get('whatsapp') or 'N/A'}
CTA URL: {data.get('ctaUrl') or 'N/A'}
Logo URL: {data.get('logoUrl') or 'N/A'}
Area: {data.get('suburb')} (radius {data.get('radiusKm')} km)
Placement: {data.get('placementType')}
POPIA Consent: {data.get('popiaConsent', False)}
Status: pending_review
"""
    send_email_notification(subject, body)


# --- Routes ---
@app.get("/api/health")
def health():
    return {
        "ok": True,
        "service": "sebenza-firestore-api",
        "projectId": os.getenv("FIREBASE_PROJECT_ID", "mindflow-ai-education"),
        "commissionRate": COMMISSION_RATE,
    }


@app.post("/api/providers/register", status_code=201)
@limiter.limit("5/minute")
def register_provider(request: Request, payload: ProviderRegistration, background_tasks: BackgroundTasks):
    if _is_honeypot_filled(payload.website):
        return {"ok": True, "provider": {"id": "ignored", "status": "queued"}}
    if not payload.popiaConsent:
        raise HTTPException(status_code=422, detail="POPIA consent is required")

    doc_ref = db.collection("providers").document()
    now_iso = datetime.now(timezone.utc).isoformat()

    record = {
        "id": doc_ref.id,
        "fullName": payload.fullName.strip(),
        "businessName": (payload.businessName or payload.fullName).strip(),
        "phone": payload.phone.strip(),
        "whatsapp": (payload.whatsapp or payload.phone).strip(),
        "socialUrl": (payload.socialUrl or "").strip(),
        "group": payload.group.strip(),
        "categories": [c.strip().lower() for c in payload.categories],
        "suburb": payload.suburb.strip(),
        "city": payload.city.strip(),
        "lat": payload.lat,
        "lng": payload.lng,
        "startingPriceZar": payload.startingPriceZar,
        "priceLabel": f"From R{int(payload.startingPriceZar)}" if payload.startingPriceZar > 0 else "Quote on request",
        "bio": (payload.bio or "").strip(),
        "onCallNow": payload.onCallNow,
        "popiaConsent": True,
        "sourceTag": (payload.sourceTag or "direct").strip()[:40],
        "verified": False,
        "isBoosted": False,
        "rating": 5.0,
        "jobsCompleted": 0,
        "commissionRate": COMMISSION_RATE,
        "createdAt": now_iso,
    }

    doc_ref.set(record)
    background_tasks.add_task(send_registration_email, doc_ref.id, record)
    return {"ok": True, "provider": record, "notifiedEmail": ", ".join(ADMIN_NOTIFY_EMAILS)}


@app.get("/api/providers")
@limiter.limit("60/minute")
def list_providers(
    request: Request,
    category: Optional[str] = None,
    group: Optional[str] = None,
    q: Optional[str] = None,
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    radiusKm: Optional[float] = Query(default=None, gt=0),
    includeUnverified: bool = False,
    _admin: Optional[dict] = Depends(require_admin_optional),
):
    if includeUnverified and not _admin:
        raise HTTPException(status_code=403, detail="Admin required for includeUnverified")

    query = db.collection("providers")
    if not includeUnverified:
        query = query.where("verified", "==", True)
    query = query.limit(200)
    docs = query.stream()

    results = []
    for doc in docs:
        p = doc.to_dict()
        if not includeUnverified and not p.get("verified", False):
            continue
        if category and category.lower() not in [c.lower() for c in p.get("categories", [])]:
            continue
        if group and p.get("group", "").lower() != group.lower():
            continue
        if q:
            term = q.lower().strip()
            haystack = " ".join([
                p.get("businessName", ""),
                p.get("fullName", ""),
                p.get("suburb", ""),
                p.get("city", ""),
                " ".join(p.get("categories", [])),
            ]).lower()
            if term not in haystack:
                continue
        if lat is not None and lng is not None and p.get("lat") is not None and p.get("lng") is not None:
            dist = round(haversine_km(lat, lng, float(p["lat"]), float(p["lng"])), 1)
            if radiusKm is not None and dist > radiusKm:
                continue
            p["distanceKm"] = dist
        else:
            p["distanceKm"] = None
        results.append(p)

    results.sort(
        key=lambda item: (
            0 if item.get("isBoosted") else 1,
            item["distanceKm"] if item["distanceKm"] is not None else 999999,
        )
    )
    return {"providers": results}


@app.patch("/api/providers/{provider_id}/verify")
def verify_provider(
    provider_id: str,
    verified: bool = True,
    isBoosted: Optional[bool] = None,
    _admin: dict = Depends(require_admin),
):
    doc_ref = db.collection("providers").document(provider_id)
    snap = doc_ref.get()
    if not snap.exists:
        raise HTTPException(status_code=404, detail="Provider not found")

    updates = {"verified": verified}
    if isBoosted is not None:
        updates["isBoosted"] = isBoosted
    doc_ref.update(updates)
    return {"ok": True, "id": provider_id, **updates}


@app.post("/api/quotes", status_code=201)
@limiter.limit("10/minute")
def create_quote(request: Request, payload: QuoteRequest):
    if _is_honeypot_filled(payload.website):
        return {"ok": True, "quote": {"id": "ignored", "estimatedAmountZar": 0, "commissionZar": 0}}

    prov_snap = db.collection("providers").document(payload.providerId).get()
    if not prov_snap.exists:
        raise HTTPException(status_code=404, detail="Provider not found")

    provider = prov_snap.to_dict()
    amount = payload.estimatedAmountZar or float(provider.get("startingPriceZar", 0))
    commission = round(amount * COMMISSION_RATE, 2)

    quote_ref = db.collection("quotes").document()
    quote_record = {
        "id": quote_ref.id,
        "providerId": provider["id"],
        "providerName": provider.get("businessName") or provider.get("fullName"),
        "categoryId": payload.categoryId or (provider.get("categories") or [None])[0],
        "customerName": payload.customerName.strip(),
        "customerPhone": payload.customerPhone.strip(),
        "jobDescription": (payload.jobDescription or "").strip(),
        "customerLat": payload.customerLat,
        "customerLng": payload.customerLng,
        "estimatedAmountZar": amount,
        "commissionRate": COMMISSION_RATE,
        "commissionZar": commission,
        "providerPayoutZar": round(amount - commission, 2),
        "status": "pending",
        "createdAt": datetime.now(timezone.utc).isoformat(),
    }
    quote_ref.set(quote_record)
    return {"ok": True, "quote": quote_record}


@app.post("/api/ads/submissions", status_code=201)
@limiter.limit("5/minute")
def submit_ad(request: Request, payload: AdSubmissionCreate, background_tasks: BackgroundTasks):
    if _is_honeypot_filled(payload.website):
        return {"ok": True, "submission": {"id": "ignored", "status": "pending_review"}}
    if not payload.popiaConsent:
        raise HTTPException(status_code=422, detail="POPIA consent is required")

    sub_ref = db.collection("ad_submissions").document()
    data = payload.model_dump(exclude={"website"})
    data.update({
        "id": sub_ref.id,
        "targetCategories": [c.strip().lower() for c in payload.targetCategories],
        "popiaConsent": True,
        "status": "pending_review",
        "createdAt": datetime.now(timezone.utc).isoformat(),
    })
    sub_ref.set(data)
    background_tasks.add_task(send_ad_submission_email, sub_ref.id, data)
    return {"ok": True, "submission": data}


@app.patch("/api/ads/submissions/{submission_id}/approve", status_code=201)
def approve_ad_submission(submission_id: str, _admin: dict = Depends(require_admin)):
    sub_ref = db.collection("ad_submissions").document(submission_id)
    snap = sub_ref.get()
    if not snap.exists:
        raise HTTPException(status_code=404, detail="Submission not found")

    sub = snap.to_dict()
    ad_ref = db.collection("ads").document()
    ad_record = {
        "id": ad_ref.id,
        "submissionId": submission_id,
        "advertiserName": sub.get("advertiserName", ""),
        "title": sub.get("title", ""),
        "offerText": sub.get("offerText", ""),
        "logoUrl": sub.get("logoUrl", ""),
        "ctaText": sub.get("ctaText", "WhatsApp"),
        "ctaUrl": sub.get("ctaUrl", ""),
        "whatsapp": sub.get("whatsapp", ""),
        "targetCategories": sub.get("targetCategories", []),
        "suburb": sub.get("suburb", "All"),
        "lat": sub.get("lat"),
        "lng": sub.get("lng"),
        "radiusKm": sub.get("radiusKm", 25.0),
        "placementType": sub.get("placementType", "banner"),
        "status": "active",
        "impressions": 0,
        "clicks": 0,
        "createdAt": datetime.now(timezone.utc).isoformat(),
    }
    ad_ref.set(ad_record)
    sub_ref.update({"status": "approved", "approvedAdId": ad_ref.id})
    return {"ok": True, "ad": ad_record}


@app.post("/api/ads", status_code=201)
@limiter.limit("5/minute")
def create_ad(
    request: Request,
    payload: AdPlacementCreate,
    _admin: dict = Depends(require_admin),
):
    ad_ref = db.collection("ads").document()
    data = payload.model_dump(exclude={"website"})
    ad_record = {
        "id": ad_ref.id,
        **data,
        "targetCategories": [c.strip().lower() for c in payload.targetCategories],
        "status": "active",
        "impressions": 0,
        "clicks": 0,
        "createdAt": datetime.now(timezone.utc).isoformat(),
    }
    ad_ref.set(ad_record)
    return {"ok": True, "ad": ad_record}


@app.get("/api/ads")
@limiter.limit("60/minute")
def get_ads(request: Request, category: Optional[str] = None, lat: Optional[float] = None, lng: Optional[float] = None):
    docs = db.collection("ads").where("status", "==", "active").stream()
    ads = []
    for doc in docs:
        ad = doc.to_dict()
        targets = ad.get("targetCategories", [])
        if category and targets and category.lower() not in targets:
            continue
        if lat is not None and lng is not None and ad.get("lat") is not None and ad.get("lng") is not None:
            dist = haversine_km(lat, lng, float(ad["lat"]), float(ad["lng"]))
            if dist > float(ad.get("radiusKm", 25)):
                continue
        ads.append(ad)
    return {"ads": ads}
