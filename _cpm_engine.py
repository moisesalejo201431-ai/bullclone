import os, time, json, hashlib, zlib, struct, base64, random, string, math, re, uuid
from copy import deepcopy
from typing import Any, Dict, List, Optional, Tuple
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests, urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

try:
    import brotli
    HAS_BROTLI = True
except ImportError:
    brotli = None
    HAS_BROTLI = False

try:
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import unpad
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False

FK = "AIzaSyBW1ZbMiUeDZHYUO2bY8Bfnf5rRgrQGPTM"
LOAD_URL = "https://europe-west1-cp-multiplayer.cloudfunctions.net/GetPlayerRecords3"
SAVE_URL = "https://europe-west1-cp-multiplayer.cloudfunctions.net/SavePlayerRecordsPartially8"
RANK_URL = "https://us-central1-cp-multiplayer.cloudfunctions.net/SetUserRating5"
CPM_CARS_FETCH_URL = "https://europe-west1-cp-multiplayer.cloudfunctions.net/GetAllCars2"
CPM_CARS_SAVE_URL = "https://europe-west1-cp-multiplayer.cloudfunctions.net/SaveCarsPartially8"

MAX_MONEY = 50_000_000
MAX_COIN = 500_000

GAME_HEADERS = {
    "Accept": "*/*",
    "Accept-Encoding": "gzip",
    "Content-Type": "application/json",
    "User-Agent": "UnityPlayer/2022.3.62f2 (UnityWebRequest/1.0, libcurl/8.10.1-DEV)",
    "X-Unity-Version": "2022.3.62f2",
}

http_session = requests.Session()
adapter = requests.adapters.HTTPAdapter(pool_connections=30, pool_maxsize=30, max_retries=2)
http_session.mount("https://", adapter)

def cpm1_ios_headers(token: str) -> Dict[str, str]:
    return {
        "accept": "*/*",
        "authorization": f"Bearer {token}",
        "content-type": "application/json; charset=utf-8",
        "user-agent": "CarParking/265 CFNetwork/3860.600.12 Darwin/25.5.0",
        "x-client-platform": "IOS",
        "x-client-version": "4.9.10",
        "x-client-deviceid": str(uuid.uuid4()).upper(),
        "x-request-nonce": str(uuid.uuid4()),
        "x-unity-version": "2022.3.62f2",
        "accept-encoding": "gzip",
        "connection": "Keep-Alive",
    }

def make_xor_key(uid: str) -> bytes:
    chars = list(str(uid or ""))
    if len(chars) >= 9:
        chars[1], chars[8] = chars[8], chars[1]
    if len(chars) >= 3:
        chars.pop(2)
    if len(chars) >= 5:
        chars.append(chars[4])
    return "".join(chars).encode("utf-8") or b"0"

def xor_bytes(data: bytes, key: bytes) -> bytes:
    return bytes(data[i] ^ key[i % len(key)] for i in range(len(data)))

def decompress(data: bytes):
    if HAS_BROTLI:
        try:
            return brotli.decompress(data)
        except Exception:
            pass
    for args in ((zlib.MAX_WBITS | 16,), tuple()):
        try:
            return zlib.decompress(data, *args)
        except Exception:
            pass
    return None

def decrypt_aes(data: bytes, key: bytes):
    if not HAS_CRYPTO:
        return None
    try:
        return unpad(AES.new(key[:16], AES.MODE_CBC, b"\x00" * 16).decrypt(data), 16)
    except Exception:
        return None

def _md5(text: str) -> bytes:
    return hashlib.md5(str(text).encode()).digest()

def _sha1(text: str) -> bytes:
    return hashlib.sha1(str(text).encode()).digest()[:16]

def build_aes_keys(uid: str, password: str = None, email: str = None) -> list:
    keys = [_md5("olzhas_carparking")]
    if password:
        keys.extend([_md5(password), _sha1(password)])
    if uid:
        keys.extend([_md5(uid), _sha1(uid)])
    if email:
        keys.append(_md5(email))
    return keys

class Reader:
    def __init__(self, data: bytes):
        self.buf, self.pos = data, 0
    def has_bytes(self, n: int) -> bool:
        return self.pos + n <= len(self.buf)
    def read_byte(self) -> int:
        if not self.has_bytes(1):
            return 0
        v = self.buf[self.pos]
        self.pos += 1
        return v
    def read_int(self) -> int:
        if not self.has_bytes(4):
            self.pos = len(self.buf)
            return 0
        v = struct.unpack_from("<i", self.buf, self.pos)[0]
        self.pos += 4
        return v
    def read_float(self) -> float:
        if not self.has_bytes(4):
            self.pos = len(self.buf)
            return 0.0
        v = struct.unpack_from("<f", self.buf, self.pos)[0]
        self.pos += 4
        return v
    def read_string(self) -> str:
        marker = self.read_int()
        if marker in (0, -1):
            return ""
        length = (-marker) - 1 if marker < -1 else marker
        if marker < -1:
            self.read_int()
        length = max(0, min(length, 1000000))
        if not self.has_bytes(length):
            return ""
        text = self.buf[self.pos:self.pos + length].decode("utf-8", errors="replace")
        self.pos += length
        return text.replace("\x00", "").strip()
    def read_list(self, item_fn):
        count = self.read_int()
        if count <= 0 or count > 1000000:
            return []
        res = []
        for _ in range(count):
            if self.pos >= len(self.buf):
                break
            val = item_fn()
            if val is not None:
                res.append(val)
        return res
    def read_dict(self) -> dict:
        count = self.read_int()
        if count <= 0 or count > 1000000:
            return {}
        return {self.read_int(): self.read_int() for _ in range(count) if self.pos < len(self.buf)}
    def read_equipment(self):
        if self.read_byte() == 0:
            return None
        return {k: self.read_list(self.read_int) for k in ["hair", "face", "beard", "cap", "mask", "top", "gloves", "bag", "pants", "shoes", "glasses", "SelectedEquipments"]} | {"Gender": self.read_int()}

def parse_player(buf: bytes) -> dict:
    r = Reader(buf)
    if r.read_byte() == 0:
        return None
    player = {"Name": r.read_string(), "money": r.read_int(), "coin": r.read_int(), "localID": r.read_string(), "boughtFsos": r.read_list(r.read_int)}
    player["FriendsID"] = r.read_list(lambda: (r.read_byte(), {"id": r.read_string(), "Name": r.read_string(), "accountID": r.read_string()})[1])
    player.update({
        "LevelsDoneTime": r.read_list(r.read_float), "floats": r.read_list(r.read_float), "integers": r.read_list(r.read_int),
        "fcar": r.read_list(r.read_int), "favouriteWheels": r.read_list(r.read_int), "favouriteVinyls": r.read_list(r.read_int),
        "favouriteEmojis": r.read_list(r.read_int), "personEquipmentsMale": r.read_equipment(), "personEquipmentsFemale": r.read_equipment()
    })
    if r.read_byte() == 0:
        player["platesData"] = None
    else:
        def read_vinyl():
            r.read_byte()
            return {"vectors": r.read_list(lambda: {"x": r.read_float(), "y": r.read_float(), "z": r.read_float()}), "v": r.read_list(r.read_string), "floats": r.read_list(r.read_float), "text": r.read_string()}
        def read_plate():
            r.read_byte()
            return {"plateId": r.read_int(), "frontCarId": r.read_int(), "rearCarId": r.read_int(), "vinyls": r.read_list(read_vinyl)}
        player["platesData"] = {"allPlates": r.read_list(read_plate)}
    if r.read_byte() == 0:
        player["carIDnStatus"] = None
    else:
        player["carIDnStatus"] = {"carGeneratedIDs": r.read_list(r.read_string), "carStatus": r.read_list(r.read_int)}
    player["allData"] = r.read_string()
    player["flags"] = r.read_dict()
    player["animations"] = r.read_list(r.read_int)
    player["emojiPacks"] = r.read_list(r.read_int)
    player["wheels"] = r.read_list(r.read_int)
    player["boughtPoliceLights"] = r.read_list(r.read_int)
    player["boughtPoliceSirens"] = r.read_list(r.read_int)
    return player

def try_parse(buf: bytes) -> dict:
    candidates = [buf, decompress(buf)]
    if candidates[1]:
        candidates.append(decompress(candidates[1]))
    for candidate in filter(None, candidates):
        if candidate[0] in (17, 23, 24):
            try:
                p = parse_player(candidate)
                if p and p.get("Name") is not None:
                    return p
            except Exception:
                pass
        try:
            clean = candidate[3:] if len(candidate) >= 3 and candidate[:2] == b"\xef\xbb" else candidate
            if clean and clean[0] == 123:
                return json.loads(clean.decode("utf-8"))
        except Exception:
            pass
    return None

def decrypt_player_record(base64_text: str, uid: str, password: str = None, email: str = None) -> dict:
    try:
        buf = base64.b64decode(base64_text)
    except Exception:
        return {"success": False, "message": "Bad base64"}
    if len(buf) < 10:
        return {"success": False, "message": "Too small"}
    direct = try_parse(buf)
    if direct:
        return {"success": True, "record": direct}
    if uid:
        try:
            decoded = decompress(xor_bytes(buf, make_xor_key(uid)))
            if decoded:
                parsed = try_parse(decoded)
                if parsed:
                    return {"success": True, "record": parsed}
        except Exception:
            pass
    for key in build_aes_keys(uid or "", password, email):
        plain = decrypt_aes(buf, key)
        if not plain:
            continue
        parsed = try_parse(plain)
        if parsed:
            return {"success": True, "record": parsed}
    return {"success": False, "message": "Could not decrypt"}

class Writer:
    def __init__(self):
        self._p: List[bytes] = []
    def write_byte(self, v):
        self._p.append(bytes([int(v or 0) & 0xFF]))
    def write_int(self, v):
        self._p.append(struct.pack("<i", int(v or 0)))
    def write_float(self, v):
        self._p.append(struct.pack("<f", float(v or 0.0)))
    def write_string(self, s):
        if s is None:
            self._p.append(struct.pack("<i", -1))
            return
        s = str(s)
        if s == "":
            self._p.append(struct.pack("<i", 0))
            return
        enc = s.encode("utf-8")
        self._p.append(struct.pack("<ii", -(len(enc)) - 1, len(s)) + enc)
    def write_list(self, lst, fn):
        if lst is None:
            self._p.append(struct.pack("<i", -1))
            return
        self._p.append(struct.pack("<i", len(lst)))
        for item in lst:
            fn(item)
    def write_equipment(self, data):
        if not data:
            self.write_byte(0)
            return
        self.write_byte(13)
        for key in ["hair", "face", "beard", "cap", "mask", "top", "gloves", "bag", "pants", "shoes", "glasses", "SelectedEquipments"]:
            self.write_list(data.get(key, []), self.write_int)
        self.write_int(data.get("Gender", 0))
    def write_plates(self, data):
        if not data:
            self.write_byte(0)
            return
        self.write_byte(1)
        plates = data.get("allPlates", [])
        self._p.append(struct.pack("<i", len(plates)))
        for plate in plates:
            self.write_byte(4)
            self.write_int(plate.get("plateId", 0))
            self.write_int(plate.get("frontCarId", 0))
            self.write_int(plate.get("rearCarId", 0))
            vinyls = plate.get("vinyls", [])
            self._p.append(struct.pack("<i", len(vinyls)))
            for vinyl in vinyls:
                self.write_byte(4)
                vecs = vinyl.get("vectors", [])
                self._p.append(struct.pack("<i", len(vecs)))
                for vec in vecs:
                    self._p.append(struct.pack("<fff", vec.get("x", 0), vec.get("y", 0), vec.get("z", 0)))
                self.write_list(vinyl.get("v", []), self.write_string)
                self.write_list(vinyl.get("floats", []), self.write_float)
                self.write_string(vinyl.get("text", ""))
    def write_car_id_status(self, data):
        if not data:
            self.write_byte(0)
            return
        self.write_byte(2)
        self.write_list(data.get("carGeneratedIDs", []), self.write_string)
        self.write_list(data.get("carStatus", []), self.write_int)
    def to_bytes(self):
        return b"".join(self._p)

FIELD_MAPPING = [
    (1, "localID"), (2, "money"), (3, "Name"), (4, "coin"), (5, "allData"),
    (6, "boughtFsos"), (7, "boughtPoliceLights"), (8, "boughtPoliceSirens"),
    (9, "FriendsID"), (10, "LevelsDoneTime"), (11, "floats"), (12, "integers"),
    (13, "fcar"), (14, "favouriteWheels"), (15, "favouriteVinyls"),
    (16, "favouriteEmojis"), (18, "emojiPacks"), (41, "personEquipmentsMale"),
    (42, "personEquipmentsFemale"), (43, "platesData"), (44, "carIDnStatus"),
    (45, "flags"), (46, "animations"), (48, "wheels")
]
INT_LIST_FIELDS = {6, 7, 8, 12, 13, 14, 15, 16, 18, 46, 48}
FLOAT_LIST_FIELDS = {10, 11}

def serialize_field(fid: int, value: Any) -> Optional[bytes]:
    w = Writer()
    if fid in (1, 3, 5):
        w.write_string(value)
        return w.to_bytes()
    if fid in (2, 4):
        w.write_int(value or 0)
        return w.to_bytes()
    if fid == 9:
        friends = value or []
        w._p.append(struct.pack("<i", len(friends)))
        for friend in friends:
            w.write_byte(3)
            w.write_string(friend.get("id", ""))
            w.write_string(friend.get("Name", ""))
            w.write_string(friend.get("accountID", ""))
        return w.to_bytes()
    if fid in INT_LIST_FIELDS:
        w.write_list(value or [], w.write_int)
        return w.to_bytes()
    if fid in FLOAT_LIST_FIELDS:
        w.write_list(value or [], w.write_float)
        return w.to_bytes()
    if fid in (41, 42):
        w.write_equipment(value)
        return w.to_bytes()
    if fid == 43:
        w.write_plates(value)
        return w.to_bytes()
    if fid == 44:
        w.write_car_id_status(value)
        return w.to_bytes()
    if fid == 45:
        w._p.append(struct.pack("<i", len(value or {})))
        for key, val in (value or {}).items():
            w.write_int(int(key))
            w.write_int(int(val))
        return w.to_bytes()
    return None

def build_payload(record: Dict[str, Any], uid: str, force_fields: Optional[set] = None) -> str:
    force_fields = set(force_fields or [])
    fields = []
    for fid, key in FIELD_MAPPING:
        value = record.get(key)
        if value is None:
            continue
        if key == "allData":
            should_send = isinstance(value, str) and len(value) > 0
        elif force_fields:
            should_send = key in force_fields
        else:
            should_send = True
        if not should_send:
            continue
        raw = serialize_field(fid, value)
        if raw is not None:
            fields.append((fid, raw))
    parts = [struct.pack("<i", len(fields))]
    for fid, raw in fields:
        parts.extend([struct.pack("<hi", fid, len(raw)), raw])
    combined = b"".join(parts)
    compressed = brotli.compress(combined) if HAS_BROTLI else zlib.compress(combined)
    encrypted = xor_bytes(compressed, make_xor_key(uid))
    return base64.b64encode(encrypted).decode("ascii")

def _post(url: str, payload: Dict[str, Any], headers: Dict[str, str], timeout: int = 15) -> Dict[str, Any]:
    try:
        clean_headers = {k: v for k, v in headers.items() if k.lower() != "host"}
        resp = http_session.post(url, json=payload, headers=clean_headers, timeout=timeout)
        try:
            return resp.json()
        except Exception:
            return {"raw": resp.text, "status": resp.status_code, "ok": False}
    except Exception:
        return {"ok": False, "message": "CONNECTION FAILED"}

def _ok_resp(value: Any) -> bool:
    if value in (1, True, "1"):
        return True
    if value in (0, False, None, "0"):
        return False
    if isinstance(value, str):
        try:
            return _ok_resp(json.loads(value.strip()))
        except Exception:
            return False
    if isinstance(value, dict):
        for k in ("result", "ok", "success"):
            if k in value:
                return _ok_resp(value[k])
    return False

def cpm_login(email: str, password: str) -> Dict[str, Any]:
    url = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={FK}"
    payload = {"email": email, "password": password, "returnSecureToken": True, "clientType": "CLIENT_TYPE_ANDROID"}
    result = _post(url, payload, GAME_HEADERS)
    if result.get("ok") is False:
        return result
    if "idToken" in result:
        return {
            "ok": True,
            "auth": result["idToken"],
            "refresh_token": result.get("refreshToken", ""),
            "firebase_uid": result.get("localId", ""),
        }
    err = "INVALID_CREDENTIALS"
    try:
        if isinstance(result.get("error"), dict):
            err = str(result["error"].get("message", "INVALID_CREDENTIALS"))
        elif isinstance(result.get("error"), str):
            err = result["error"]
    except Exception:
        pass
    return {"ok": False, "message": err.upper()[:80]}

def cpm_register(email: str, password: str) -> Dict[str, Any]:
    url = f"https://identitytoolkit.googleapis.com/v1/accounts:signUp?key={FK}"
    payload = {"email": email, "password": password, "returnSecureToken": True, "clientType": "CLIENT_TYPE_ANDROID"}
    result = _post(url, payload, GAME_HEADERS)
    if result.get("ok") is False:
        return result
    if "idToken" in result:
        return {
            "ok": True,
            "auth": result["idToken"],
            "refresh_token": result.get("refreshToken", ""),
            "firebase_uid": result.get("localId", ""),
        }
    err = "REGISTRATION_FAILED"
    try:
        if isinstance(result.get("error"), dict):
            err = str(result["error"].get("message", "FAILED"))
    except Exception:
        pass
    return {"ok": False, "message": err.upper()[:80]}

def cpm_load_record(auth: str, fuid: str, password: str = None, email: str = None) -> Optional[Dict[str, Any]]:
    res = _post(LOAD_URL, {"data": None}, {**GAME_HEADERS, "Authorization": f"Bearer {auth}"})
    if res.get("ok") is False or not res.get("result"):
        return None
    dec = decrypt_player_record(res["result"], fuid, password, email)
    if dec.get("success") and dec.get("record"):
        return dec["record"]
    return None

def cpm_send_record(auth: str, record: Dict[str, Any], fuid: str, force_fields: Optional[set] = None) -> Tuple[bool, str]:
    if not fuid:
        return False, "NO_FIREBASE_UID"
    try:
        payload = build_payload(record, fuid, force_fields=force_fields)
        headers = {
            **GAME_HEADERS,
            "Authorization": f"Bearer {auth}",
            "Connection": "Keep-Alive",
            "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 12; Pixel 6 Build/SD1A.210817.036)"
        }
        res = _post(SAVE_URL, {"data": {"data": payload, "deviceId": fuid[:8]}}, headers)
        if res.get("ok") is False:
            return False, res.get("message", "API TIMEOUT")
        if res and _ok_resp(res):
            return True, "OK"
        return False, "SAVE-FAILED"
    except Exception as e:
        return False, str(e)

CPM_FIELD_NAMES = {
    1: "CarID", 2: "dataVersion", 3: "vectors", 4: "floats", 5: "gears",
    6: "typeToInstall", 7: "BoughtParts", 8: "texts", 9: "flagID",
    10: "fsoData", 11: "installedPoliceLights", 12: "Vynils", 13: "WindowVinyls",
}

def cpm1_write_memorypack_string(s):
    if s is None or s == "":
        return struct.pack("<i", 0)
    sb = str(s).encode("utf-8")
    return struct.pack("<ii", -len(sb) - 1, len(sb)) + sb

def cpm1_looks_like_base64(val):
    if not isinstance(val, str):
        return False
    if len(val) < 4 or len(val) % 4 != 0:
        return False
    return bool(re.match(r"^[A-Za-z0-9+/]+={0,2}$", val))

def cpm1_deserialize_string_list(b64):
    if not b64 or not isinstance(b64, str):
        return []
    try:
        compressed = base64.b64decode(b64)
    except Exception:
        return []
    decompressed = decompress(compressed) or compressed
    if not decompressed or len(decompressed) < 4:
        return []
    out = []
    count = struct.unpack_from("<i", decompressed, 0)[0]
    pos = 4
    if count <= 0 or count > 100000:
        return []
    for _ in range(count):
        if pos + 4 > len(decompressed):
            break
        marker = struct.unpack_from("<i", decompressed, pos)[0]
        pos += 4
        if marker == 0:
            out.append("")
            continue
        if marker == -1:
            break
        if marker < -1:
            byte_len = -marker - 1
            if pos + 4 > len(decompressed):
                break
            pos += 4
        else:
            byte_len = marker
        if pos + byte_len > len(decompressed):
            break
        s = decompressed[pos:pos + byte_len].decode("utf-8", errors="replace")
        pos += byte_len
        out.append(s.replace("\x00", "").strip())
    return out

def cpm1_generate_random_cpm_id():
    return "".join(random.choice(string.ascii_uppercase) for _ in range(2)) + "".join(random.choice(string.digits) for _ in range(6))

def cpm1_generated_id_from_car(car):
    for k in ("generatedID", "generatedId", "carGeneratedID", "carGeneratedId"):
        v = car.get(k)
        if v and isinstance(v, str):
            return v
    texts = car.get("texts")
    if isinstance(texts, str):
        texts = cpm1_deserialize_string_list(texts)
    if isinstance(texts, list):
        for v in texts:
            if v and isinstance(v, str) and "_" in v and re.search(r"\d", v):
                return v
    return None

def cpm1_replace_uid_in_value(value, src_uid, tgt_uid):
    if not src_uid or src_uid == tgt_uid:
        return value
    if isinstance(value, str):
        if cpm1_looks_like_base64(value):
            return value
        return value.replace(str(src_uid), str(tgt_uid))
    if isinstance(value, list):
        return [cpm1_replace_uid_in_value(v, src_uid, tgt_uid) for v in value]
    if isinstance(value, dict):
        return {k: cpm1_replace_uid_in_value(v, src_uid, tgt_uid) for k, v in value.items()}
    return value

def cpm1_normalize_car_physics(car):
    if not isinstance(car, dict):
        return car
    floats = car.get("floats")
    if isinstance(floats, list):
        out = []
        for v in floats:
            try:
                f = float(v)
            except Exception:
                f = 0.0
            if math.isnan(f) or math.isinf(f):
                f = 0.0
            if abs(f) > 1e4:
                f = max(-1e4, min(1e4, f))
            out.append(f)
        for idx in (5, 6, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 35, 36, 37, 38, 39, 43):
            if idx < len(out) and abs(out[idx]) > 80:
                out[idx] = max(-20.0, min(20.0, out[idx]))
        car["floats"] = out
    gears = car.get("gears")
    if isinstance(gears, list):
        gout = []
        for v in gears:
            try:
                f = float(v)
            except Exception:
                f = -10.0
            if math.isnan(f) or math.isinf(f):
                f = -10.0
            if abs(f) > 50:
                f = max(-50.0, min(50.0, f))
            gout.append(f)
        car["gears"] = gout
    vectors = car.get("vectors")
    if isinstance(vectors, list):
        vout = []
        for idx, vec in enumerate(vectors):
            if not isinstance(vec, dict):
                vout.append({"x": 0.0, "y": 0.0, "z": 0.0})
                continue
            try:
                x = float(vec.get("x") or 0)
                y = float(vec.get("y") or 0)
                z = float(vec.get("z") or 0)
            except Exception:
                x = y = z = 0.0
            if math.isnan(x) or math.isinf(x): x = 0.0
            if math.isnan(y) or math.isinf(y): y = 0.0
            if math.isnan(z) or math.isinf(z): z = 0.0
            def soft(v):
                if abs(v) <= 5.0: return v
                if abs(v) > 200: return max(-30.0, min(30.0, v))
                if abs(v) > 50: return max(-15.0, min(15.0, v))
                return v
            if idx <= 2 and abs(y) > 10:
                y = max(-2.0, min(2.0, y))
            vout.append({"x": soft(x), "y": soft(y), "z": soft(z)})
        car["vectors"] = vout
    for junk in ("source_slot", "sourceSlot", "one_car"):
        car.pop(junk, None)
    return car

def cpm1_prepare_car(stock_car, cpm_id):
    car_copy = json.loads(json.dumps(stock_car))
    car_id = int(car_copy.get("CarID") or 0)
    for junk in ("source_slot", "sourceSlot", "one_car", "car_id"):
        car_copy.pop(junk, None)
    if isinstance(car_copy.get("Vynils"), dict):
        car_copy["Vynils"]["CarID"] = car_id
    texts = car_copy.get("texts")
    if isinstance(texts, str):
        texts = cpm1_deserialize_string_list(texts)
    if not isinstance(texts, list):
        texts = []
    while len(texts) < 4:
        texts.append("")
    orig = texts[2]
    if isinstance(orig, str) and "_" in orig:
        parts = orig.split("_")
        texts[2] = f"{cpm_id}_" + "_".join(parts[1:])
    else:
        texts[2] = f"{cpm_id}_{car_id}XX000"
    car_copy["texts"] = texts
    return cpm1_normalize_car_physics(car_copy)

def cpm1_build_car_entries(cars, cpm_id):
    entries = []
    for car in cars:
        try:
            cid = int(car.get("CarID"))
        except Exception:
            continue
        if cid < 0:
            continue
        gen = cpm1_generated_id_from_car(car) or f"{cpm_id}_{cid}XX000"
        entries.append([cid, gen])
    return entries

def cpm1_entries_to_sparse(car_entries):
    if not car_entries:
        return {"carGeneratedIDs": [], "carStatus": []}
    ids = [int(e[0]) for e in car_entries if str(e[0]).isdigit() and int(e[0]) >= 0]
    if not ids:
        return {"carGeneratedIDs": [], "carStatus": []}
    max_id = max(ids)
    gen_ids = [""] * (max_id + 1)
    statuses = [0] * (max_id + 1)
    for e in car_entries:
        try:
            cid = int(e[0])
        except Exception:
            continue
        if 0 <= cid <= max_id:
            gen_ids[cid] = str(e[1]) if e[1] is not None else ""
            statuses[cid] = 1
    return {"carGeneratedIDs": gen_ids, "carStatus": statuses}

def cpm1_sanitize_car_for_encoding(car):
    clean = {}
    for key, value in car.items():
        if isinstance(value, str) and cpm1_looks_like_base64(value):
            clean[key] = value
            continue
        if key == "floats":
            out = [float(v) if v is not None else 0.0 for v in (value if isinstance(value, list) else [])]
            while len(out) < 48:
                out.append(0.0)
            clean[key] = out
        elif key == "gears":
            clean[key] = [float(v) if v is not None else -10.0 for v in (value if isinstance(value, list) else [])]
        elif key == "vectors":
            out = []
            for vec in (value if isinstance(value, list) else []):
                if isinstance(vec, dict):
                    out.append({"x": float(vec.get("x") or 0), "y": float(vec.get("y") or 0), "z": float(vec.get("z") or 0)})
                else:
                    out.append({"x": 0.0, "y": 0.0, "z": 0.0})
            clean[key] = out
        elif key in ("typeToInstall", "BoughtParts", "fsoData", "installedPoliceLights"):
            clean[key] = [int(v) if v is not None else 0 for v in (value if isinstance(value, list) else [])]
        elif key == "texts":
            clean[key] = [str(v) if v is not None else "" for v in (value if isinstance(value, list) else [])]
        elif key in ("CarID", "dataVersion", "flagID"):
            try:
                clean[key] = int(value)
            except Exception:
                clean[key] = 0
        else:
            clean[key] = value
    return clean

def cpm1_encode_field_value_binary(name, value):
    if name == "vectors":
        value = value if isinstance(value, list) else []
        buf = struct.pack("<i", len(value))
        for vec in value:
            buf += struct.pack("<fff", float(vec.get("x") or 0), float(vec.get("y") or 0), float(vec.get("z") or 0))
        return buf
    if name in ("floats", "gears"):
        value = value if isinstance(value, list) else []
        buf = struct.pack("<i", len(value))
        for v in value:
            buf += struct.pack("<f", float(v))
        return buf
    if name in ("typeToInstall", "BoughtParts", "fsoData", "installedPoliceLights"):
        value = value if isinstance(value, list) else []
        buf = struct.pack("<i", len(value))
        for v in value:
            buf += struct.pack("<i", int(v))
        return buf
    if name == "texts":
        value = value if isinstance(value, list) else []
        buf = struct.pack("<i", len(value))
        for v in value:
            buf += cpm1_write_memorypack_string(str(v) if v is not None else "")
        return buf
    if name == "Vynils":
        if not isinstance(value, dict) or not isinstance(value.get("allVynils"), list):
            return b""
        fc = int(value.get("_fieldCount", 2) or 2)
        parts = [bytes([fc & 0xFF])]
        if fc == 0:
            return b"".join(parts)
        parts.append(struct.pack("<i", len(value["allVynils"])))
        for vinyl in value["allVynils"]:
            if not isinstance(vinyl, dict):
                parts.append(bytes([0]))
                continue
            vfc = int(vinyl.get("_fieldCount", 6) or 6)
            parts.append(bytes([vfc & 0xFF]))
            if vfc == 0:
                continue
            for fn in ("position", "scaleRotation", "iconPosition"):
                vec = vinyl.get(fn) if isinstance(vinyl.get(fn), dict) else {}
                parts.append(struct.pack("<fff", float(vec.get("x") or 0), float(vec.get("y") or 0), float(vec.get("z") or 0)))
            parts.append(cpm1_write_memorypack_string(str(vinyl.get("text", "") or "")))
            parts.append(struct.pack("<I", int(vinyl.get("color", 0) or 0) & 0xFFFFFFFF))
            parts.append(struct.pack("<q", int(vinyl.get("packedData", 0) or 0)))
        if fc >= 2:
            carid = int(value.get("CarID") or 0)
            parts.append(struct.pack("<i", carid))
        return b"".join(parts)
    if name == "WindowVinyls":
        value = value if isinstance(value, list) else []
        parts = [struct.pack("<i", len(value))]
        for vinyl in value:
            if not isinstance(vinyl, dict):
                parts.append(bytes([0]))
                continue
            vfc = int(vinyl.get("_fieldCount", 6) or 6)
            parts.append(bytes([vfc & 0xFF]))
            if vfc == 0:
                continue
            for fn in ("position", "scaleRotation", "iconPosition"):
                vec = vinyl.get(fn) if isinstance(vinyl.get(fn), dict) else {}
                parts.append(struct.pack("<fff", float(vec.get("x") or 0), float(vec.get("y") or 0), float(vec.get("z") or 0)))
            parts.append(cpm1_write_memorypack_string(str(vinyl.get("text", "") or "")))
            parts.append(struct.pack("<I", int(vinyl.get("color", 0) or 0) & 0xFFFFFFFF))
            parts.append(struct.pack("<q", int(vinyl.get("packedData", 0) or 0)))
        return b"".join(parts)
    return b""

def cpm1_encode_car_to_memorypack(car):
    fields = []
    for fid, name in CPM_FIELD_NAMES.items():
        if name in car and car[name] is not None:
            fields.append((fid, name, car[name]))
    fields.sort(key=lambda x: x[0])
    parts = [struct.pack("<i", len(fields))]
    for fid, name, value in fields:
        parts.append(struct.pack("<h", fid))
        if name in ("CarID", "dataVersion", "flagID"):
            parts.append(cpm1_write_memorypack_string(str(int(value))))
        elif isinstance(value, str) and cpm1_looks_like_base64(value):
            parts.append(cpm1_write_memorypack_string(value))
        else:
            binv = cpm1_encode_field_value_binary(name, value)
            compressed = brotli.compress(binv, quality=4) if HAS_BROTLI else zlib.compress(binv)
            parts.append(cpm1_write_memorypack_string(base64.b64encode(compressed).decode("ascii")))
    return b"".join(parts)

def cpm1_encrypt_car_for_save(car, uid):
    car = cpm1_normalize_car_physics(car)
    clean = cpm1_sanitize_car_for_encoding(car)
    key = make_xor_key(uid)
    mp = cpm1_encode_car_to_memorypack(clean)
    compressed = brotli.compress(mp, quality=4) if HAS_BROTLI else zlib.compress(mp)
    encrypted = xor_bytes(compressed, key)
    return "__ver1__" + base64.b64encode(encrypted).decode("ascii")

def cpm1_fetch_cars_v2(token: str) -> Dict[str, Any]:
    try:
        resp = http_session.post(CPM_CARS_FETCH_URL, json={"data": ""}, headers=cpm1_ios_headers(token), timeout=15)
        if resp.status_code < 200 or resp.status_code >= 300:
            return {"success": False, "error": f"HTTP {resp.status_code}", "cars": []}
        parsed = resp.json() if resp.text else {}
        if isinstance(parsed, str):
            try:
                parsed = json.loads(parsed)
            except Exception:
                pass
        raw_result = None
        if isinstance(parsed, dict):
            if parsed.get("result") is not None:
                raw_result = parsed["result"]
            elif isinstance(parsed.get("data"), dict) and parsed["data"].get("result") is not None:
                raw_result = parsed["data"]["result"]
        if raw_result is None:
            return {"success": True, "cars": []}
        cars = []
        try:
            cars = json.loads(raw_result)
        except Exception:
            m = re.search(r"\[\s*\{[\s\S]*\}\s*\]", str(raw_result))
            if m:
                try:
                    cars = json.loads(m.group(0))
                except Exception:
                    pass
        return {"success": True, "cars": cars if isinstance(cars, list) else []}
    except Exception as e:
        return {"success": False, "error": str(e), "cars": []}

def cpm1_save_car_encrypted_v2(token: str, car: dict, uid: str) -> bool:
    try:
        payload = cpm1_encrypt_car_for_save(car, uid)
    except Exception:
        return False
    headers = cpm1_ios_headers(token)
    for _ in range(2):
        try:
            resp = http_session.post(CPM_CARS_SAVE_URL, json={"data": payload}, headers=headers, timeout=15)
            if resp.status_code < 300:
                return True
        except Exception:
            pass
    return False

def _rand_gmail() -> str:
    n = random.randint(9, 13)
    chars = "".join(random.choice(string.ascii_lowercase) for _ in range(n))
    digits = str(random.randint(100, 9999))
    return f"{chars}{digits}@gmail.com"

PROFILE_CLONE_FIELDS = (
    "money", "coin", "floats", "integers",
    "boughtFsos", "boughtPoliceLights", "boughtPoliceSirens",
    "wheels", "animations", "emojiPacks",
    "favouriteWheels", "favouriteVinyls", "favouriteEmojis",
    "LevelsDoneTime", "personEquipmentsMale", "personEquipmentsFemale",
    "platesData", "flags", "fcar", "allData"
)

def verify_and_analyze_source(src_email: str, src_pass: str) -> Dict[str, Any]:
    lr = cpm_login(src_email, src_pass)
    if not lr.get("ok"):
        return {"ok": False, "message": "La cuenta origen no funciona o credenciales incorrectas."}
    auth = lr["auth"]
    fuid = lr["firebase_uid"]
    rec = cpm_load_record(auth, fuid, src_pass, src_email)
    if not rec or rec.get("Name") is None:
        return {"ok": False, "message": "La cuenta no tiene perfil válido en CPM1."}
    fr = cpm1_fetch_cars_v2(auth)
    cars = fr.get("cars", []) if fr.get("success") else []
    return {
        "ok": True,
        "source_uid": fuid,
        "record": rec,
        "cars": cars,
    }

def create_and_verify_single_clone(src_record: Dict[str, Any], src_cars: List[Dict[str, Any]], source_uid: str, fixed_password: str) -> Dict[str, Any]:
    t_email = _rand_gmail()
    t_pass = str(fixed_password)

    reg = cpm_register(t_email, t_pass)
    if not reg.get("ok"):
        return {"ok": False}

    t_auth = reg["auth"]
    t_fuid = reg["firebase_uid"]
    cpm_id = cpm1_generate_random_cpm_id()

    target_record = {
        "Name": "Player",
        "localID": cpm_id,
        "money": min(int(src_record.get("money") or 25000), MAX_MONEY),
        "coin": min(int(src_record.get("coin") or 0), MAX_COIN),
    }

    for field in PROFILE_CLONE_FIELDS:
        if field in ("money", "coin"):
            continue
        if field in src_record and src_record[field] is not None:
            val = deepcopy(src_record[field])
            if field == "allData" and isinstance(val, str):
                try:
                    ad_obj = json.loads(val)
                    if isinstance(ad_obj, dict):
                        for k in list(ad_obj.keys()):
                            kl = str(k).lower()
                            if "friend" in kl or kl in ("localid", "id", "playerid"):
                                ad_obj.pop(k, None)
                        val = json.dumps(ad_obj)
                except Exception:
                    pass
            target_record[field] = val

    rating_data = {
        "RatingData": {
            "time": 1e22, "cars": 1e16, "car_fix": 1e13, "car_collided": 1e12,
            "car_exchange": 1e13, "car_trade": 1e13, "car_wash": 1e13, "slicer_cut": 1e13,
            "drift_max": 1e14, "drift": 1e14, "cargo": 1e5, "delivery": 1e5,
            "race_win": 3e20, "taxi": 1e10, "levels": 10000990000, "gifts": 1e9,
            "fuel": 1e10, "offroad": 1e10, "speed_banner": 1e9, "reactions": 1e17,
            "run": 1e9, "real_estate": 1e9, "t_distance": 1e10, "treasure": 1e10,
            "block_post": 1e10, "push_ups": 1e12, "burnt_tire": 1e10, "passanger_distance": 1e8
        }
    }

    prepared_cars = []
    if src_cars:
        for car in src_cars:
            try:
                c2 = deepcopy(car)
                if source_uid:
                    c2 = cpm1_replace_uid_in_value(c2, source_uid, t_fuid)
                prepared_cars.append(cpm1_prepare_car(c2, cpm_id))
            except Exception:
                pass
        entries = cpm1_build_car_entries(prepared_cars, cpm_id)
        target_record["carIDnStatus"] = cpm1_entries_to_sparse(entries)

    saved_ok, _ = cpm_send_record(t_auth, target_record, t_fuid)
    if not saved_ok:
        return {"ok": False}

    try:
        _post(RANK_URL, {"data": json.dumps(rating_data)}, {**GAME_HEADERS, "Authorization": f"Bearer {t_auth}"}, timeout=8)
    except Exception:
        pass

    if prepared_cars:
        with ThreadPoolExecutor(max_workers=5) as ex:
            futs = [ex.submit(cpm1_save_car_encrypted_v2, t_auth, car, t_fuid) for car in prepared_cars]
            for f in as_completed(futs):
                f.result()

    verify_login = cpm_login(t_email, t_pass)
    if not verify_login.get("ok"):
        return {"ok": False}

    v_auth = verify_login["auth"]
    v_fuid = verify_login["firebase_uid"]
    v_rec = cpm_load_record(v_auth, v_fuid, t_pass, t_email)
    if not v_rec or v_rec.get("Name") is None:
        return {"ok": False}

    if prepared_cars:
        v_cars = cpm1_fetch_cars_v2(v_auth)
        if not v_cars.get("success") or len(v_cars.get("cars", [])) == 0:
            return {"ok": False}

    return {
        "ok": True,
        "account": f"{t_email}:{t_pass}"
    }
