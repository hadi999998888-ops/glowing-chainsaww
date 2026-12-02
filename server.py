import os, re, uuid, sqlite3, secrets, hmac, hashlib
from pathlib import Path
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, Header, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "hazardstudio.sqlite3"
UPLOAD_DIR = ROOT / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
ADMIN_SECRET = os.getenv("ADMIN_SECRET", "")
BOT_USERNAME = os.getenv("BOT_USERNAME", "RamazanStudiobot").lstrip("@")
app = FastAPI(title="Hazard Studio API")

def db():
    c=sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory=sqlite3.Row
    return c

def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS licenses(
          code TEXT PRIMARY KEY,key_type TEXT NOT NULL,days INTEGER NOT NULL,max_uses INTEGER NOT NULL,
          uses INTEGER NOT NULL DEFAULT 0,expires_at TEXT,device_id TEXT,note TEXT DEFAULT '',
          request_id TEXT UNIQUE,created_at TEXT NOT NULL, product_id INTEGER, telegram_id INTEGER)""")
        c.execute("""CREATE TABLE IF NOT EXISTS products(
          id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,file TEXT NOT NULL,
          created_at TEXT NOT NULL, price INTEGER NOT NULL DEFAULT 120, days INTEGER NOT NULL DEFAULT 0)""")
        c.execute("""CREATE TABLE IF NOT EXISTS connections(
          code TEXT PRIMARY KEY, telegram_id INTEGER, created_at TEXT NOT NULL)""")
        # Migrate older installations without deleting existing data.
        for table, col, definition in [
          ("licenses","product_id","INTEGER"),("licenses","telegram_id","INTEGER"),
          ("products","price","INTEGER NOT NULL DEFAULT 120"),("products","days","INTEGER NOT NULL DEFAULT 0")]:
            names=[r["name"] for r in c.execute(f"PRAGMA table_info({table})")]
            if col not in names: c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {definition}")
init_db()

def require_admin(token):
    if not ADMIN_SECRET or not secrets.compare_digest(token or "", ADMIN_SECRET):
        raise HTTPException(401,"Неверный секрет администратора")

def signed_session(code, telegram_id):
    raw=f"{code}:{telegram_id}"
    sig=hmac.new(ADMIN_SECRET.encode(),raw.encode(),hashlib.sha256).hexdigest()
    return raw+":"+sig

def verify_session(token):
    try:
        code, tid, sig=token.split(":")
        expected=signed_session(code,int(tid)).split(":")[2]
        if not hmac.compare_digest(sig,expected): raise ValueError()
        with db() as c:
            row=c.execute("SELECT telegram_id FROM connections WHERE code=?",(code,)).fetchone()
        if not row or row["telegram_id"] != int(tid): raise ValueError()
        return int(tid)
    except Exception: raise HTTPException(401,"Сначала привяжите Telegram через бота")

def license_row(key, device, tg_id=None):
    if not key or not device: raise HTTPException(401,"Нужен ключ и ID устройства")
    with db() as c: row=c.execute("SELECT * FROM licenses WHERE code=?",(key.upper(),)).fetchone()
    if not row: raise HTTPException(403,"Ключ не найден")
    if row["expires_at"] and datetime.now(timezone.utc)>=datetime.fromisoformat(row["expires_at"]):
        raise HTTPException(403,"Срок действия доступа истёк")
    if row["telegram_id"] is not None and row["telegram_id"] != tg_id:
        raise HTTPException(403,"Этот доступ выдан другому Telegram-аккаунту")
    if row["key_type"]=="paid":
        if row["device_id"] and row["device_id"] != device: raise HTTPException(403,"Доступ уже привязан к другому устройству")
        if not row["device_id"]:
            with db() as c: c.execute("UPDATE licenses SET device_id=? WHERE code=?",(device,key.upper()))
    return row

class KeyRequest(BaseModel):
    days:int=Field(ge=0,le=36500)
    key_type:str=Field(default="paid",pattern="^(paid|giveaway)$")
    uses:int=Field(default=1,ge=1,le=10000)
    request_id:str|None=None
    note:str=""
    product_id:int|None=None
    telegram_id:int|None=None

@app.get("/",response_class=HTMLResponse)
def home():
    p=ROOT/"index.html"
    if not p.exists(): raise HTTPException(404,"index.html не найден")
    return p.read_text(encoding="utf-8")
@app.get("/health")
def health(): return {"status":"ok"}

@app.get("/api/public/products")
def public_products():
    with db() as c: rows=c.execute("SELECT id,name,price,days FROM products ORDER BY id DESC").fetchall()
    return [dict(r) for r in rows]

@app.post("/api/connect/start")
def connect_start():
    code=secrets.token_urlsafe(18)
    with db() as c: c.execute("INSERT INTO connections(code,created_at) VALUES(?,?)",(code,datetime.now(timezone.utc).isoformat()))
    return {"code":code,"url":f"https://t.me/{BOT_USERNAME}?start=connect_{code}"}
@app.post("/api/connect/complete")
def connect_complete(payload:dict, x_bot_secret:str|None=Header(default=None)):
    # Bot-to-server shared secret; separate from public browser session.
    if not ADMIN_SECRET or not secrets.compare_digest(x_bot_secret or "",ADMIN_SECRET):
        raise HTTPException(401,"Bot auth failed")
    code=str(payload.get("code","")); tid=int(payload.get("telegram_id",0))
    with db() as c:
        cur=c.execute("UPDATE connections SET telegram_id=? WHERE code=? AND telegram_id IS NULL",(tid,code))
        if cur.rowcount != 1: raise HTTPException(404,"Ссылка устарела или уже использована")
    return {"ok":True}
@app.get("/api/connect/status")
def connect_status(code:str):
    with db() as c: row=c.execute("SELECT telegram_id FROM connections WHERE code=?",(code,)).fetchone()
    if not row: raise HTTPException(404,"Сессия не найдена")
    if row["telegram_id"] is None: return {"connected":False}
    return {"connected":True,"session":signed_session(code,row["telegram_id"])}

@app.get("/api/admin/check")
def admin_check(x_admin_token:str|None=Header(default=None)):
    require_admin(x_admin_token); return {"ok":True}

@app.post("/api/admin/keys")
def create_key(p:KeyRequest,x_admin_token:str|None=Header(default=None)):
    require_admin(x_admin_token)
    code="HZ-"+secrets.token_hex(8).upper(); now=datetime.now(timezone.utc)
    expiry=None if p.days==0 else (now+timedelta(days=p.days)).isoformat()
    with db() as c:
        if p.request_id:
            old=c.execute("SELECT code,max_uses,uses FROM licenses WHERE request_id=?",(p.request_id,)).fetchone()
            if old:return {"key":old["code"],"activations":old["max_uses"]-old["uses"]}
        c.execute("""INSERT INTO licenses(code,key_type,days,max_uses,uses,expires_at,note,request_id,created_at,product_id,telegram_id)
          VALUES(?,?,?,?,?,?,?,?,?,?,?)""",(code,p.key_type,p.days,1 if p.key_type=="paid" else p.uses,0,expiry,p.note[:500],p.request_id,now.isoformat(),p.product_id,p.telegram_id))
    return {"key":code,"activations":1}

@app.get("/api/admin/keys")
def list_keys(x_admin_token:str|None=Header(default=None)):
    require_admin(x_admin_token)
    with db() as c: rows=c.execute("""SELECT l.code,l.key_type,l.days,l.max_uses,l.uses,l.telegram_id,p.name product
      FROM licenses l LEFT JOIN products p ON p.id=l.product_id ORDER BY l.created_at DESC LIMIT 100""").fetchall()
    return [dict(r) for r in rows]

@app.post("/api/activate")
def activate(p:dict):
    key=str(p.get("key","")).strip().upper(); device=str(p.get("device_id","")).strip()
    session=str(p.get("session",""))
    if not key or not device: raise HTTPException(400,"Введите ключ")
    tg=verify_session(session)
    row=license_row(key,device,tg)
    return {"message":"Доступ успешно активирован и привязан к вашему Telegram.","products":get_products(row["product_id"])}

def get_products(product_id=None):
    # A license without a product assignment must never unlock the whole catalog.
    if product_id is None: return []
    with db() as c:
        rows=c.execute("SELECT id,name,file FROM products WHERE id=?",(product_id,)).fetchall()
    return [dict(r) for r in rows]

@app.get("/api/products")
def products(x_license_key:str|None=Header(default=None),x_device_id:str|None=Header(default=None),x_tg_session:str|None=Header(default=None)):
    tg=verify_session(x_tg_session or "")
    row=license_row(x_license_key,x_device_id,tg)
    return get_products(row["product_id"])

@app.post("/api/admin/products")
async def upload_product(name:str=Form(...),price:int=Form(...),days:int=Form(0),file:UploadFile=File(...),x_admin_token:str|None=Header(default=None)):
    require_admin(x_admin_token)
    clean=name.strip()[:100]
    if not clean: raise HTTPException(400,"Укажите название")
    if price<100 or price>150: raise HTTPException(400,"Цена товара должна быть от 100 до 150 ₽")
    if days<0 or days>36500: raise HTTPException(400,"Некорректный срок")
    suffix=Path(file.filename or "file.bin").suffix[:12]
    stored=uuid.uuid4().hex+suffix; target=UPLOAD_DIR/stored; total=0
    try:
        with target.open("wb") as out:
            while chunk:=await file.read(1024*1024):
                total+=len(chunk)
                if total>50*1024*1024: raise HTTPException(413,"Файл больше 50 МБ")
                out.write(chunk)
    except Exception:
        target.unlink(missing_ok=True); raise
    with db() as c:c.execute("INSERT INTO products(name,file,created_at,price,days) VALUES(?,?,?,?,?)",(clean,stored,datetime.now(timezone.utc).isoformat(),price,days))
    return {"message":"Товар опубликован с индивидуальной ценой."}

@app.get("/files/{filename}")
def download_file(filename:str,license_key:str,device_id:str,session:str):
    tg=verify_session(session); lic=license_row(license_key,device_id,tg)
    with db() as c:
        row=c.execute("SELECT name,file FROM products WHERE file=? AND id=?",(filename,lic["product_id"])).fetchone()
    if not row: raise HTTPException(403,"Этот товар не входит в ваш доступ")
    path=UPLOAD_DIR/row["file"]
    if not path.is_file():raise HTTPException(404,"Файл отсутствует")
    return FileResponse(path,filename=path.name)
