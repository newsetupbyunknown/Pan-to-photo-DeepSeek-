import os
import re
import json
import base64
import time
import random
import string
from datetime import datetime
from urllib.parse import urlparse, parse_qs

from flask import Flask, request, jsonify
import requests
from playwright.sync_api import sync_playwright

from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes, padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

app = Flask(__name__)

# ===================== CONFIG =====================
K3 = "bJHUlQb0eWJnp3NFiLB8CGyZHHPSe5sg"
API = "https://motorapi.choiceinsurance.in/v1"
WIDGET_URL = "https://choiceinsurance.in/motor-insurance?type=bike"
WARMUP_URL = "https://choiceinsurance.in/"
EKYC_URL = "https://ekyc-prod.hdfcergo.com/e-kyc/V2/primary/newLiteApi"
CHANNEL = "CHOICE INSURANCE BROKING INDIA PVT LTD A1"

UA = ("Mozilla/5.0 (Linux; Android 11; M2006C3MII) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/157.0.8103.50 Mobile Safari/537.36")

PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
DOB_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

def log(msg): print(f"[*] {msg}", flush=True)

# ===================== CRYPTO =====================
def derive_key() -> bytes:
    import hashlib
    h = hashlib.sha1(K3.encode()).hexdigest()
    return PBKDF2HMAC(
        algorithm=hashes.SHA512(), length=32, salt=h.encode(),
        iterations=9921, backend=default_backend(),
    ).derive(K3.encode())

AES_KEY = derive_key()

def encrypt(data: dict) -> str:
    import hashlib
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
    except Exception:
        return {"error": "decrypt_failed"}

# ===================== PLAYWRIGHT CAPTCHA BYPASS =====================
def get_bearer_via_browser():
    """Launches headless Chromium, loads Choice Insurance, and steals the Bearer token."""
    log("Launching stealth Chromium...")
    found = {}
    
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-blink-features=AutomationControlled"]
        )
        context = browser.new_context(
            user_agent=UA, locale="en-IN", timezone_id="Asia/Kolkata",
            viewport={"width": 412, "height": 915}, is_mobile=True, has_touch=True
        )
        
        # Anti-bot detection script
        context.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
            "window.chrome={runtime:{}};"
            "Object.defineProperty(navigator,'plugins',{get:()=>[1,2,3]});"
        )
        
        page = context.new_page()

        def on_response(resp):
            if "auth/init" in resp.url:
                try:
                    b = (resp.json() or {}).get("body") or {}
                    if b.get("token"):
                        found["bearer"] = b["token"]
                        log("Bearer token captured!")
                except:
                    pass

        page.on("response", on_response)
        
        try:
            log(f"Navigating to {WARMUP_URL}...")
            page.goto(WARMUP_URL, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(1500)
            
            log(f"Navigating to {WIDGET_URL}...")
            page.goto(WIDGET_URL, wait_until="domcontentloaded", timeout=60000)
            
            # Wait for token
            for _ in range(30):
                if found.get("bearer"):
                    break
                page.wait_for_timeout(1000)
                
        finally:
            browser.close()
            
    if found.get("bearer"):
        return found["bearer"]
    raise RuntimeError("Could not capture Bearer token. Maybe the website changed.")

# ===================== API CHAIN =====================
def split_name(name: str) -> tuple:
    parts = [p for p in re.split(r"\s+", (name or "").strip()) if p]
    if not parts: return "", "Kumar", "Singh"
    if len(parts) == 1: return "", "Kumar", parts[0]
    if len(parts) == 2: return "", parts[0], parts[1]
    return parts[0], " ".join(parts[1:-1]), parts[-1]

def run_kyc_flow(pan, name, dob, reg="MP54MC5612"):
    bearer = get_bearer_via_browser()
    
    s = requests.Session()
    s.headers.update({
        "User-Agent": UA, "Accept": "application/json", "Content-Type": "application/json",
        "Origin": "https://choiceinsurance.in", "Referer": "https://choiceinsurance.in/",
        "source": "connect_referral_link", "Authorization": f"Bearer {bearer}"
    })

    log("Priming KYC flow...")
    try: s.post(f"{API}/signzy/vahan/vehicleRtoDetails", json={"regnNo": reg, "vehicleType": "bike", "is_edit": "N"}, timeout=20)
    except: pass
    
    mob = "9" + "".join(random.choices(string.digits, k=9))
    payload = {
        "vehicle_type": "private", "vehicle_category": "two_wheeler", "partner_agent_id": "C0118614",
        "widget_source": "connect_referral_link", "widget_initialize_url": WIDGET_URL,
        "vehicle_reg_number": reg, "vehicle_reg_date": "2018-09-27", "manufacturing_year": "2018",
        "vehicle_rto": reg[:4], "vehicle_make": "HERO MOTOCORP", "vehicle_model": "HF DELUXE",
        "vehicle_variant": "ELEC ST DRUM BRAKE (100CC) Petrol|2STR", "fuel_type": "PETROL", "cc": "97.0", "is_mmv": "N",
        "previous_policy": {"is_previous_policy_exist": "Yes", "plan_type": "Comprehensive", "previous_policy_type": "Comprehensive", "previous_policy_expiry_date": "2019-08-22", "previous_insurer_company": "Acko General Insurance Ltd", "previous_insurer_code": "ACKO", "previous_od_insurer": None, "is_claim_in_last_year": "No", "previous_no_claim_bonus": "0"},
        "customer_details": {"name": "Test User", "mobile": mob, "email": "test@test.com"},
    }
    s.post(f"{API}/store-enquiry", json=payload, timeout=20).raise_for_status()
    
    for path, body in (
        ("get-quote", {"insurer_code": "HDFCERGO", "request_type": "BUY_NOW"}),
        ("save-enquiry-step", {"request_type": "KYC"}),
        ("get-config", {"insurer_code": "HDFCERGO", "config_type": "kyc", "customer_type": "Individual", "refresh_key": "no"}),
    ):
        s.post(f"{API}/{path}", json=body, timeout=20)

    log(f"Requesting CKYC redirect for {pan}...")
    _, middle, last = split_name(name)
    r = s.post(f"{API}/ckyc/store", json={"customer_type": "Individual", "document_type": "pan_number", "document_number": pan, "middle_name": middle, "last_name": last, "date_of_birth": dob}, timeout=20)
    
    if r.status_code == 404: raise ValueError("No CKYC record found for this PAN/DOB")
    r.raise_for_status()
    redirect = ((r.json() or {}).get("body") or {}).get("redirect_url") or ""
    
    peh = parse_qs(urlparse(redirect).query).get("token", [None])[0]
    if not peh: raise ValueError("Pehchaan token missing")

    log("Fetching eKYC data...")
    ek_headers = {"User-Agent": UA, "Accept": "application/json", "Content-Type": "application/json", "Origin": "https://pehchaan.hdfcergo.com", "Referer": "https://pehchaan.hdfcergo.com/", "token": peh}
    ek_payload = {"enc_request": encrypt({"pan": pan, "txn_id": None, "channel": CHANNEL, "uniqueId": ""})}
    
    r2 = requests.post(EKYC_URL, json=ek_payload, headers=ek_headers, timeout=20)
    j = r2.json()
    raw = decrypt(j["enc_response"]) if "enc_response" in j else j
    
    if not isinstance(raw, dict) or not raw.get("success"):
        raise ValueError("Decryption failed or no data returned")
        
    return raw.get("data") or {}

# ===================== FLASK ROUTES =====================
@app.route("/api/pan", methods=["GET"])
def api_pan():
    pan = request.args.get("pan", "").upper().strip()
    name = request.args.get("name", "").strip()
    dob = request.args.get("dob", "").strip() # YYYY-MM-DD
    
    if not PAN_RE.fullmatch(pan) or not name or not DOB_RE.fullmatch(dob):
        return jsonify({"success": False, "error": "Invalid params. Need pan, name, dob(YYYY-MM-DD)"}), 400

    try:
        data = run_kyc_flow(pan, name, dob)
        
        # Helper to find photo
        def find_photo(d):
            for sub in [d] + list(d.values()):
                if isinstance(sub, dict):
                    for k, v in sub.items():
                        if "photo" in k.lower() or "image" in k.lower():
                            if isinstance(v, str) and len(v) > 100:
                                return v
            return None
            
        photo = find_photo(data)
        
        return jsonify({
            "success": True,
            "photo": photo,
            "data": data
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/")
def home():
    return jsonify({"status": "ok", "msg": "Use /api/pan?pan=XXXX&name=NAME&dob=YYYY-MM-DD"})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)
