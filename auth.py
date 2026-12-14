# shoonya_token.py
# Shoonya Access Token Generator - Python Version
# Kaam: Login URL kholo -> Redirect URL (GET URL) se code nikalo -> Token banao -> CSV + Session me save karo
# Chalane ka tarika: python shoonya_token.py

import hashlib
import json
import csv
import os
import webbrowser
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

# --- Files ---
CONFIG_FILE = "shoonya_config.json"   # Client ID, User ID, Secret Code ek baar save hoga
CSV_FILE = "shoonya_tokens.csv"        # Har baar ki token history
SESSION_FILE = "shoonya_session.json"  # Current session - isse bar-bar login nahi karna padega

DEFAULT_CLIENT_ID = "FA291532_U"


def get_login_url(client_id):
    # Tumhara wala hi URL pattern
    return f"https://trade.shoonya.com/OAuthlogin/investor-entry-level/login?api_key={client_id}&route_to={client_id}"


def load_config():
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except:
            return {}
    return {}


def save_config(config):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)
    print(f"[OK] Config save ho gayi: {CONFIG_FILE}")


def load_session():
    if os.path.exists(SESSION_FILE):
        try:
            with open(SESSION_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except:
            return None
    return None


def save_session(session):
    with open(SESSION_FILE, "w", encoding="utf-8") as f:
        json.dump(session, f, indent=2)
    print(f"[OK] Session save ho gayi: {SESSION_FILE}")


def is_session_valid(session):
    # Token 24 ghante valid hota hai, hum 23 ghante tak hi reuse karenge safe side ke liye
    if not session or "susertoken" not in session:
        return False
    try:
        expiry = datetime.fromisoformat(session["expiry_at"])
        return datetime.now() < expiry
    except:
        return False


def extract_code(pasted_text):
    """
    User jo bhi paste karega - poora GET URL ya sirf code - dono se code nikal lega
    Example URL: https://example.com/?code=ABC123  ya  https://.../?auth_code=ABC
    """
    pasted_text = pasted_text.strip()
    if not pasted_text:
        return ""
    # Agar poora URL hai
    if pasted_text.startswith("http"):
        parsed = urllib.parse.urlparse(pasted_text)
        qs = urllib.parse.parse_qs(parsed.query)
        # Shoonya kabhi 'code' bhejta hai, kabhi 'auth_code'
        for key in ["code", "auth_code", "authCode"]:
            if key in qs:
                return qs[key][0]
        # Agar ? ke baad code= aise hi hai to manual split
        if "code=" in pasted_text:
            return pasted_text.split("code=")[-1].split("&")[0].strip()
        return pasted_text
    # Agar user ne "code=ABC" aisa paste kiya
    if "code=" in pasted_text:
        return pasted_text.split("code=")[-1].split("&")[0].strip()
    # Warna jo paste kiya wahi code hai
    return pasted_text


def make_checksum(client_id, secret_code, auth_code):
    # Formula: SHA256(ClientID + SecretCode + AuthCode)
    raw = (client_id + secret_code + auth_code).encode()
    return hashlib.sha256(raw).hexdigest()


def gen_access_token(user_id, auth_code, checksum):
    """
    Shoonya GenAcsTok API call
    Body format: jData=<JSON> , Content-Type: text/plain
    """
    url = "https://api.shoonya.com/NorenWClientAPI/GenAcsTok"
    payload = {"uid": user_id, "code": auth_code, "appkey": checksum}
    body = ("jData=" + urllib.parse.quote(json.dumps(payload))).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "text/plain"}, method="POST")
    print("Shoonya se token maang rahe hai...")
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read().decode("utf-8")
        return json.loads(data)


def save_to_csv(row):
    file_exists = os.path.exists(CSV_FILE)
    with open(CSV_FILE, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["date_time", "user_id", "client_id", "auth_code", "checksum", "susertoken", "actid", "expiry_at", "status"])
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)
    print(f"[OK] CSV me save ho gaya: {CSV_FILE}")


def main():
    print("=" * 55)
    print("  SHOONYA TOKEN GENERATOR - Python")
    print("  Login -> Code -> Token -> CSV + Session Save")
    print("=" * 55)

    # 1. Pehle purana session check karo - agar valid hai to dobara login ki zaroorat nahi
    old_session = load_session()
    if old_session and is_session_valid(old_session):
        print(f"\nPurana session abhi valid hai!")
        print(f"User: {old_session.get('user_id')}")
        print(f"Expiry: {old_session.get('expiry_at')}")
        print(f"Token: {old_session.get('susertoken')}")
        choice = input("\nKya isi token ko use karna hai? (y = haan / n = naya banao): ").strip().lower()
        if choice in ["", "y", "yes", "ha", "haan"]:
            print("\nPurana token hi use karo. Naya banane ki zaroorat nahi.")
            return old_session

    # 2. Config load / pehli baar maango
    config = load_config()
    client_id = config.get("client_id") or input(f"Client ID / API Key [{DEFAULT_CLIENT_ID}]: ").strip() or DEFAULT_CLIENT_ID
    user_id = config.get("user_id") or input("User ID (Shoonya Login ID): ").strip()
    secret_code = config.get("secret_code") or input("Secret Code (Shoonya Dashboard > API Key se): ").strip()

    if not user_id or not secret_code:
        print("[ERROR] User ID aur Secret Code dono zaroori hai.")
        return None

    # Config save karo taaki agli baar dobara na maangna pade
    config.update({"client_id": client_id, "user_id": user_id, "secret_code": secret_code})
    save_config(config)

    # 3. Login URL kholo
    login_url = get_login_url(client_id)
    print("\n--- STEP 1: LOGIN ---")
    print(f"Login URL: {login_url}")
    print("Browser me ye URL khul raha hai...")
    try:
        webbrowser.open(login_url)
    except:
        print("Browser auto nahi khula, upar wala URL manually kholo.")

    print("\nLogin karo - User ID, Password, TOTP daal ke.")
    print("Login ke baad jo redirect URL milega (GET URL), usko copy karo.")

    # 4. GET URL / Code paste karo
    print("\n--- STEP 2: CODE PASTE KARO ---")
    pasted = input("Yaha redirect URL ya sirf code paste karo aur Enter dabao: ").strip()
    auth_code = extract_code(pasted)

    if not auth_code:
        print("[ERROR] Code nahi mila. Dobara try karo.")
        return None

    print(f"[OK] Auth Code mil gaya: {auth_code}")

    # 5. Checksum + Token
    checksum = make_checksum(client_id, secret_code, auth_code)
    print(f"Checksum ban gaya: {checksum}")

    try:
        result = gen_access_token(user_id, auth_code, checksum)
    except Exception as e:
        print(f"[ERROR] Token banane me fail: {e}")
        print("Internet check karo ya code dobara login karke lao - code sirf ek baar chalta hai.")
        return None

    print("\n--- SHOONYA RESPONSE ---")
    print(json.dumps(result, indent=2))

    if result.get("stat") != "Ok" or "susertoken" not in result:
        print(f"[ERROR] Token nahi bana. Wajah: {result.get('emsg', result)}")
        return None

    susertoken = result["susertoken"]
    actid = result.get("actid", "")
    now = datetime.now()
    expiry = now + timedelta(hours=23)  # 24 ghante valid, 23 pe expiry maan rahe hai safe ke liye

    print("\n" + "=" * 55)
    print("  TOKEN MIL GAYA!")
    print(f"  susertoken: {susertoken}")
    print(f"  actid: {actid}")
    print(f"  Expiry: {expiry}")
    print("  Ise apni website / Smart Eye me paste karo")
    print("=" * 55)

    # 6. CSV me save karo - har baar ki history
    csv_row = {
        "date_time": now.isoformat(timespec="seconds"),
        "user_id": user_id,
        "client_id": client_id,
        "auth_code": auth_code,
        "checksum": checksum,
        "susertoken": susertoken,
        "actid": actid,
        "expiry_at": expiry.isoformat(timespec="seconds"),
        "status": "Ok"
    }
    save_to_csv(csv_row)

    # 7. Session me save karo - taaki agli baar direct use ho sake
    session = {
        "user_id": user_id,
        "client_id": client_id,
        "susertoken": susertoken,
        "actid": actid,
        "auth_code": auth_code,
        "checksum": checksum,
        "generated_at": now.isoformat(timespec="seconds"),
        "expiry_at": expiry.isoformat(timespec="seconds")
    }
    save_session(session)

    print("\nHo gaya! Ab tum is token ko kahi bhi use kar sakte ho:")
    print(f"  Authorization: Bearer {susertoken}")
    print("\nAgli baar script chalane pe agar session valid hoga to dobara login nahi maangega.")
    return session


# Dusri file se import karke bhi use kar sakte ho
def get_valid_token():
    """Kisi aur script se call karo - agar session valid hai to token de dega, nahi to None"""
    s = load_session()
    if s and is_session_valid(s):
        return s["susertoken"]
    return None


if __name__ == "__main__":
    main()
