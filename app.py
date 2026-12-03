import os
import re
import json
import base64
import time
import random
import string
import hashlib
from urllib.parse import urlparse, parse_qs

from flask import Flask, request, jsonify
import requests

from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes, padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

app = Flask(__name__)

# ===================== CONFIG =====================
K3 = "bJHUlQb0eWJnp3NFiLB8CGyZHHPSe5sg"
API = "https://motorapi.choiceinsurance.in/v1"
WIDGET_URL = "https://choiceinsurance.in/motor-insurance?type=bike"
EKYC_URL = "https://ekyc-prod.hdfcergo.com/e-kyc/V2/primary/newLiteApi"
CHANNEL = "CHOICE INSURANCE BROKING INDIA PVT LTD A1"
SITEKEY = "6Ld0ujwuAAAAAAaD9FkNtcq72UW3x8E0sKo_xtAH"

SOLVER_URL = os.getenv("CAPTCHA_SOLVER", "https://captcha-iota-wine.vercel.app/solve")
SOLVER_TIMEOUT = int(os.getenv("SOLVER_TIMEOUT", "90"))
CAPSOLVER_KEY = os.getenv("CAPSOLVER_KEY", "")

UA = ("Mozilla/5.0 (Linux; Android 11; M2006C3MII) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/157.0.8103.50 Mobile Safari/537.36")

PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
DOB_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

def log(msg): print(f"[*] {msg}", flush=True)

# ===================== CRYPTO =====================
def derive_key() -> bytes:
    h = hashlib.sha1(K3.encode()).hexdigest()
    return PBKDF2HMAC(
        algorithm=hashes.SHA512(), length=32, salt=h.encode(),
        iterations=9921, backend=default_backend(),
    ).derive(K3.encode())

AES_KEY = derive_key()

def encrypt(data: dict) -> str:
    plain = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    iv = hashlib.md5(str(time.time_ns()).encode()).digest()
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plain.encode()) + padder.finalize()
    enc = Cipher(algorithms.AES(AES_KEY), modes.CBC(iv), backend=default_backend()).encryptor()
    ct = enc.update(padded) + enc.finalize()
    return base64.b64encode(iv).decode() + ":" + base64.b64encode(ct).decode()

def decrypt(enc_str: str) -> dict:
    def fix_pad(s): return s + "=" * (-len(s) % 4)
    try:
        a, b = enc_str.split(":")
        iv = base64.b64decode(fix_pad(a))
        ct = base64.b64decode(fix_pad(b))
        dec = Cipher(algorithms.AES(AES_KEY), modes.CBC(iv), backend=default_backend()).decryptor()
        padded = dec.update(ct) + dec.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        return json.loads((unpadder.update(padded) + unpadder.finalize()).decode())
    except Exception as e:
        log(f"decrypt failed: {e}")
        return {"error": "decrypt_failed"}

# ===================== CAPTCHA SOLVERS =====================
def solve_external() -> str:
    payloads = [
        {"type": "recaptcha", "websiteURL": WIDGET_URL, "websiteKey": SITEKEY, "isInvisible": True},
        {"type": "ReCaptchaV2TaskProxyLess", "websiteURL": WIDGET_URL, "websiteKey": SITEKEY, "isInvisible": True},
        {"url": WIDGET_URL, "sitekey": SITEKEY, "invisible": True},
        {"pageurl": WIDGET_URL, "sitekey": SITEKEY},
    ]
    last = "no attempt"
    for pl in payloads:
        try:
            log(f"external solver: trying {pl.get('type') or 'url-form'}")
            r = requests.post(SOLVER_URL, json=pl, timeout=SOLVER_TIMEOUT)
            if r.status_code != 200:
                last = f"http {r.status_code}: {r.text[:150]}"
                continue
            d = r.json()
            tok = (d.get("text") or d.get("token") or d.get("gRecaptchaResponse")
                   or d.get("result") or d.get("captcha"))
            if tok and len(str(tok)) > 20:
                log(f"external solver: token len={len(str(tok))}")
                return str(tok).strip()
            last = f"no token: {json.dumps(d)[:200]}"
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
    raise RuntimeError(f"external solver failed: {last}")

def solve_capsolver() -> str:
    if not CAPSOLVER_KEY:
        raise RuntimeError("CAPSOLVER_KEY not set")
    task = {
        "clientKey": CAPSOLVER_KEY,
        "task": {"type": "ReCaptchaV2TaskProxyLess", "websiteURL": WIDGET_URL,
                 "websiteKey": SITEKEY, "isInvisible": True},
    }
    r = requests.post("https://api.capsolver.com/createTask", json=task, timeout=30).json()
    if r.get("errorId"):
        raise RuntimeError(f"capsolver createTask: {r.get('errorDescription')}")
    task_id = r["taskId"]
    deadline = time.time() + 180
    while time.time() < deadline:
        time.sleep(4)
        res = requests.post("https://api.capsolver.com/getTaskResult",
                            json={"clientKey": CAPSOLVER_KEY, "taskId": task_id},
                            timeout=30).json()
        if res.get("status") == "ready":
            return res["solution"]["gRecaptchaResponse"]
        if res.get("errorId"):
            raise RuntimeError(f"capsolver: {res.get('errorDescription')}")
    raise RuntimeError("capsolver timeout")

def get_captcha_token() -> str:
    errors = []
    try:
        return solve_external()
    except Exception as e:
        errors.append(f"external: {e}")
        log(f"external failed: {e}")
    if CAPSOLVER_KEY:
        try:
            return solve_capsolver()
        except Exception as e:
            errors.append(f"capsolver: {e}")
            log(f"capsolver failed: {e}")
    raise RuntimeError("all solvers failed → " + " | ".join(errors))

# ===================== AUTH =====================
def get_bearer() -> str:
    last = ""
    for i in range(3):
        token = get_captcha_token()
        log(f"auth/init attempt {i+1} (token len={len(token)})")
        r = requests.get(
            f"{API}/auth/init?uuid=&vehicle_type=bike&source=connect_referral_link",
            headers={
                "User-Agent": UA, "Accept": "application/json",
                "Content-Type": "application/json",
                "Origin": "https://choiceinsurance.in",
                "Referer": "https://choiceinsurance.in/",
                "source": "connect_referral_link",
                "Captcha-Token": token,
            },
            timeout=25,
        )
        log(f"auth/init → {r.status_code}")
        if r.status_code == 401:
            last = r.text[:200]
            continue
        r.raise_for_status()
        bearer = ((r.json() or {}).get("body") or {}).get("token")
        if bearer:
            return bearer
        last = "no token in body"
    raise RuntimeError(f"auth/init failed: {last}")

# ===================== HELPERS =====================
def split_name(name: str) -> tuple:
    parts = [p for p in re.split(r"\s+", (name or "").strip()) if p]
    if not parts: return "", "Kumar", "Singh"
    if len(parts) == 1: return "", "Kumar", parts[0]
    if len(parts) == 2: return "", parts[0], parts[1]
    return parts[0], " ".join(parts[1:-1]), parts[-1]

def _norm_key(k): return re.sub(r"[\s_\-.]", "", k).lower()

def _dicts(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _dicts(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _dicts(v)

def pick(d, *keys, default=None):
    norm = {_norm_key(k) for k in keys}
    for sub in _dicts(d):
        for k, v in sub.items():
            if _norm_key(k) in norm and v not in (None, "", [], {}):
                return v
    return default

PHOTO_KEYS = ("photo", "profile_image", "profileimage", "profile_photo",
              "profilephoto", "image", "img", "photo_base64", "photobase64",
              "photo_image", "customerphoto", "kycphoto", "profileimageurl",
              "photourl", "imageurl", "photograph", "photo_file")

def looks_like_image(v):
    if not isinstance(v, str): return False
    s = v.strip()
    if s.startswith("data:image"): return True
    if re.match(r"^https?://", s) and re.search(r"\.(jpe?g|png|gif|webp|bmp)(\?|$)", s, re.I): return True
    if len(s) > 400 and re.fullmatch(r"[A-Za-z0-9+/=\s]+", s): return True
    return False

def find_photo(d):
    norm = {_norm_key(k) for k in PHOTO_KEYS}
    for sub in _dicts(d):
        for k, v in sub.items():
            if _norm_key(k) in norm and looks_like_image(v):
                return v
    for sub in _dicts(d):
        for v in sub.values():
            if looks_like_image(v):
                return v
    return None

MAGIC = ((b"\xff\xd8\xff", "jpg"), (b"\x89PNG", "png"), (b"GIF8", "gif"), (b"BM", "bmp"))
MIME = {"jpg": "image/jpeg", "png": "image/png", "gif": "image/gif",
        "webp": "image/webp", "bmp": "image/bmp"}

def sniff_ext(blob):
    for sig, ext in MAGIC:
        if blob.startswith(sig): return ext
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP": return "webp"
    return "bin"

def photo_to_data_uri(raw):
    raw = raw.strip()
    m = re.match(r"^data:image/([A-Za-z0-9.+-]+);base64,(.*)$", raw, re.S)
    if m:
        subtype = m.group(1).lower()
        b64 = re.sub(r"\s+", "", m.group(2))
        blob = base64.b64decode(b64 + "=" * (-len(b64) % 4))
        ext = {"jpeg": "jpg"}.get(subtype, subtype)
        return f"data:image/{subtype};base64,{b64}", blob, ext
    if re.match(r"^https?://", raw):
        r = requests.get(raw, timeout=30)
        r.raise_for_status()
        blob = r.content
        ext = sniff_ext(blob)
        b64 = base64.b64encode(blob).decode()
        return f"data:{MIME.get(ext, f'image/{ext}')};base64,{b64}", blob, ext
    b64 = re.sub(r"\s+", "", raw)
    blob = base64.b64decode(b64 + "=" * (-len(b64) % 4))
    ext = sniff_ext(blob)
    return f"data:{MIME.get(ext, f'image/{ext}')};base64,{b64}", blob, ext

# ===================== KYC FLOW =====================
def run_kyc_flow(pan, name, dob, reg="MP54MC5612"):
    bearer = get_bearer()

    s = requests.Session()
    s.headers.update({
        "User-Agent": UA, "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": "https://choiceinsurance.in",
        "Referer": "https://choiceinsurance.in/",
        "source": "connect_referral_link",
        "Authorization": f"Bearer {bearer}",
    })

    try:
        s.post(f"{API}/widget-source", json={"widget_source": "connect_referral_link"}, timeout=20)
    except Exception as e:
        log(f"widget-source skip: {e}")

    log("Prime KYC flow...")
    try:
        s.post(f"{API}/signzy/vahan/vehicleRtoDetails",
               json={"regnNo": reg, "vehicleType": "bike", "is_edit": "N"}, timeout=20)
    except Exception:
        pass

    mob = "9" + "".join(random.choices(string.digits, k=9))
    payload = {
        "vehicle_type": "private", "vehicle_category": "two_wheeler",
        "partner_agent_id": "C0118614", "agent_code": "",
        "widget_source": "connect_referral_link", "widget_initialize_url": WIDGET_URL,
        "vehicle_reg_number": reg, "vehicle_reg_date": "2018-09-27",
        "manufacturing_year": "2018", "vehicle_rto": reg[:4],
        "vehicle_make": "HERO MOTOCORP", "vehicle_model": "HF DELUXE",
        "vehicle_variant": "ELEC ST DRUM BRAKE (100CC) Petrol|2STR",
        "fuel_type": "PETROL", "cc": "97.0", "is_mmv": "N",
        "previous_policy": {
            "is_previous_policy_exist": "Yes", "plan_type": "Comprehensive",
            "previous_policy_type": "Comprehensive",
            "previous_policy_expiry_date": "2019-08-22",
            "previous_insurer_company": "Acko General Insurance Ltd",
            "previous_insurer_code": "ACKO", "previous_od_insurer": None,
            "is_claim_in_last_year": "No", "previous_no_claim_bonus": "0",
        },
        "customer_details": {"name": name or "Test User", "mobile": mob,
                             "email": f"u{random.randint(1000,9999)}@gmail.com"},
    }
    r = s.post(f"{API}/store-enquiry", json=payload, timeout=20)
    log(f"store-enquiry → {r.status_code}")
    r.raise_for_status()

    for path, body in (
        ("get-quote", {"insurer_code": "HDFCERGO", "request_type": "BUY_NOW"}),
        ("save-enquiry-step", {"request_type": "KYC"}),
        ("get-config", {"insurer_code": "HDFCERGO", "config_type": "kyc",
                        "customer_type": "Individual", "refresh_key": "no"}),
    ):
        try:
            rr = s.post(f"{API}/{path}", json=body, timeout=20)
            log(f"{path} → {rr.status_code}")
        except Exception as e:
            log(f"{path} skip: {e}")

    log(f"ckyc/store for {pan}...")
    _, middle, last = split_name(name)
    r = s.post(f"{API}/ckyc/store", json={
        "customer_type": "Individual", "document_type": "pan_number",
        "document_number": pan, "middle_name": middle, "last_name": last,
        "date_of_birth": dob,
    }, timeout=20)
    log(f"ckyc/store → {r.status_code}")

    if r.status_code == 404:
        raise ValueError("No CKYC record for this PAN/DOB")
    r.raise_for_status()
    redirect = ((r.json() or {}).get("body") or {}).get("redirect_url") or ""
    if not redirect:
        raise ValueError("No redirect_url from ckyc/store")

    peh = parse_qs(urlparse(redirect).query).get("token", [None])[0]
    if not peh:
        raise ValueError("Pehchaan token missing from redirect")

    log("Calling HDFC eKYC...")
    ek_headers = {
        "User-Agent": UA, "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": "https://pehchaan.hdfcergo.com",
        "Referer": "https://pehchaan.hdfcergo.com/",
        "token": peh,
    }
    ek_payload = {"enc_request": encrypt({"pan": pan, "txn_id": None,
                                          "channel": CHANNEL, "uniqueId": ""})}
    r2 = requests.post(EKYC_URL, json=ek_payload, headers=ek_headers, timeout=25)
    log(f"eKYC → {r2.status_code}")
    r2.raise_for_status()
    j = r2.json()
    raw = decrypt(j["enc_response"]) if "enc_response" in j else j

    if not isinstance(raw, dict) or not raw.get("success"):
        msg = raw.get("message") if isinstance(raw, dict) else str(raw)[:200]
        raise ValueError(f"eKYC returned no data: {msg}")
    return raw.get("data") or {}

# ===================== FLASK ROUTES =====================
@app.route("/api/pan", methods=["GET"])
def api_pan():
    pan = request.args.get("pan", "").upper().strip()
    name = request.args.get("name", "").strip()
    dob = request.args.get("dob", "").strip()

    if not PAN_RE.fullmatch(pan):
        return jsonify({"success": False, "error": "Invalid PAN"}), 400
    if not name:
        return jsonify({"success": False, "error": "name required"}), 400
    if not DOB_RE.fullmatch(dob):
        return jsonify({"success": False, "error": "dob required YYYY-MM-DD"}), 400

    try:
        data = run_kyc_flow(pan, name, dob)
        photo_raw = find_photo(data)

        photo_b64 = None
        photo_mime = None
        photo_bytes = 0
        if photo_raw:
            try:
                data_uri, blob, ext = photo_to_data_uri(photo_raw)
                photo_b64 = data_uri.split(",", 1)[1]
                photo_mime = MIME.get(ext, f"image/{ext}")
                photo_bytes = len(blob)
                with open(f"/tmp/{pan}.{ext}", "wb") as fh:
                    fh.write(blob)
            except Exception as e:
                log(f"photo normalize failed: {e}")

        return jsonify({
            "success": True,
            "pan": pan,
            "name": pick(data, "name", "customerName", "fullName", "full_name") or name,
            "fatherName": pick(data, "fatherName", "father_name", "fatherSpouseName"),
            "dob": pick(data, "dob", "dateOfBirth", "date_of_birth", "birthDate") or dob,
            "gender": pick(data, "gender", "sex"),
            "ckycNumber": pick(data, "ckycNumber", "ckyc_number", "ckycNo"),
            "ckycRefId": pick(data, "ckycRefId", "ckyc_ref_id", "refId"),
            "kycId": pick(data, "kyc_id", "kycId", "kycID"),
            "address": pick(data, "address", "permanentAddress", "permanent_address",
                            "corrAddress", "correspondenceAddress"),
            "photo_b64": photo_b64,
            "photo_mime": photo_mime,
            "photo_bytes": photo_bytes,
            "raw": data,
        })
    except Exception as e:
        log(f"ERROR: {type(e).__name__}: {e}")
        return jsonify({"success": False, "error": str(e),
                        "type": type(e).__name__}), 500

@app.route("/api/health")
def health():
    return jsonify({"ok": True, "solver": SOLVER_URL,
                    "capsolver": bool(CAPSOLVER_KEY)})

@app.route("/")
def home():
    return jsonify({
        "status": "ok",
        "usage": "/api/pan?pan=XXXXX9999X&name=FULL%20NAME&dob=YYYY-MM-DD",
        "health": "/api/health",
    })

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False)