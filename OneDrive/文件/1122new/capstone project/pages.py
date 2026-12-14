"""靜態頁面：病人端 PWA、量測頁、舊網址轉址。"""
import os
import re

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse

from db import BASE_DIR

router = APIRouter()

# ===== 手機 App（PWA）：讓手機用瀏覽器開 http://電腦IP:8000/ 就能使用、並「加入主畫面」 =====
from fastapi.responses import FileResponse

_PWA_FILES = {
    "index.css": "text/css",
    "manifest.webmanifest": "application/manifest+json",
    "sw.js": "application/javascript",
}


DIST_DIR = os.path.join(BASE_DIR, "dist")


def _built_page():
    """預先編譯版（_frontend_build/build.js 產生）；index.html 比它新就視為過期，改用原始頁面。"""
    built = os.path.join(DIST_DIR, "index.html")
    try:
        fresh = os.path.getmtime(built) >= os.path.getmtime(os.path.join(BASE_DIR, "index.html"))
        ok = fresh and all(os.path.isfile(os.path.join(DIST_DIR, n)) for n in _ASSETS)
    except OSError:
        return None
    return built if ok else None


_ASSETS = {
    "app.js": ("application/javascript", "no-cache"),
    "react.production.min.js": ("application/javascript", "public, max-age=86400"),
    "react-dom.production.min.js": ("application/javascript", "public, max-age=86400"),
}


@router.get("/assets/{filename}", include_in_schema=False)
def built_asset(filename: str):
    if filename not in _ASSETS or not os.path.isfile(os.path.join(DIST_DIR, filename)):
        raise HTTPException(status_code=404, detail="Not Found")
    media, cache = _ASSETS[filename]
    return FileResponse(os.path.join(DIST_DIR, filename), media_type=media, headers={"Cache-Control": cache})


@router.get("/", response_class=HTMLResponse)
def patient_app_page():
    page = _built_page() or os.path.join(BASE_DIR, "index.html")
    return FileResponse(page, media_type="text/html", headers={"Cache-Control": "no-cache"})


@router.get("/index.html", response_class=HTMLResponse)
def patient_app_page_alias():
    return patient_app_page()


def _pwa_file(filename: str):
    headers = {"Cache-Control": "no-cache"}
    if filename == "sw.js":
        headers["Service-Worker-Allowed"] = "/"
    return FileResponse(os.path.join(BASE_DIR, filename), media_type=_PWA_FILES[filename], headers=headers)


@router.get("/index.css", include_in_schema=False)
def pwa_css():
    return _pwa_file("index.css")


@router.get("/manifest.webmanifest", include_in_schema=False)
def pwa_manifest():
    return _pwa_file("manifest.webmanifest")


@router.get("/sw.js", include_in_schema=False)
def pwa_service_worker():
    return _pwa_file("sw.js")


# 舊網址（直接用檔名）一律導到正確頁面，避免書籤或舊連結出現 {"detail":"Not Found"}
_LEGACY_PAGES = {"/staff.html": "/staff", "/admin_today.html": "/api/admin/today", "/admin_clinic.html": "/api/admin/clinic",
                 "/point.html": "/point", "/rom.html": "/rom", "/admin": "/staff", "/login": "/staff"}


def _legacy_redirect(path: str):
    from fastapi.responses import RedirectResponse
    return RedirectResponse(_LEGACY_PAGES[path], status_code=307)


for _old in _LEGACY_PAGES:
    router.add_api_route(_old, (lambda p=_old: _legacy_redirect(p)), methods=["GET"], include_in_schema=False)
@router.get("/voicetest", response_class=HTMLResponse)
def voice_test_page():
    # 語音辨識準確率測試（給專題測試用：逐句唸、算修正前後的字元錯誤率，可匯出 CSV）
    return FileResponse(os.path.join(BASE_DIR, "voice_test.html"), media_type="text/html", headers={"Cache-Control": "no-cache"})


@router.get("/point", response_class=HTMLResponse)
def point_page():
    # 鏡頭指出痛點（MediaPipe 姿勢辨識判斷食指指著哪個部位，影像不上傳）
    return FileResponse(os.path.join(BASE_DIR, "point.html"), media_type="text/html", headers={"Cache-Control": "no-cache"})


@router.get("/rom", response_class=HTMLResponse)
def rom_page():
    # 鏡頭量測關節角度（MediaPipe 姿勢辨識，影像不上傳）
    return FileResponse(os.path.join(BASE_DIR, "rom.html"), media_type="text/html", headers={"Cache-Control": "no-cache"})


@router.get("/icons/{filename}", include_in_schema=False)
def pwa_icon(filename: str):
    if not re.fullmatch(r"[a-z0-9\-]+\.png", filename):
        raise HTTPException(status_code=404, detail="Not Found")
    path = os.path.join(BASE_DIR, "icons", filename)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Not Found")
    return FileResponse(path, media_type="image/png")
