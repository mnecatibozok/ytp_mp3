"""
YouTube -> MP3 dönüştürücü (tek dosya: arayüz + komut satırı + toplu indirme)

Kurulum:
    pip install "yt-dlp[default]"   (JS çözücü yt-dlp-ejs dahil; YouTube için gerekli)
    Deno (YouTube için gerekli):  python -m pip install deno   (winget yoksa bu; winget ile: winget install -e --id DenoLand.Deno, yönetici olmayan CMD'den)
    pip install pygame-ce     (isteğe bağlı: program içindeki müzik çalar için;
                               Python 3.13/3.14'te 'pygame' kurulmaz, pygame-ce kullanın)
    ffmpeg (PATH'e ekli olmalı)
        Windows : winget install ffmpeg
        Linux   : sudo apt install ffmpeg
        macOS   : brew install ffmpeg
        Termux  : pkg install python ffmpeg && pip install yt-dlp

KULLANIM
  1) Arayüz (argümansız):
        python youtube_mp3.py

  2) Komut satırı:
        python youtube_mp3.py "https://youtu.be/XXXX"
        python youtube_mp3.py "LINK1" "LINK2" -o ~/Music -q 256
        python youtube_mp3.py -f linkler.txt          # her satırda bir link
        python youtube_mp3.py "PLAYLIST_LINKI"        # playlist otomatik algılanır
        python youtube_mp3.py "WATCH_LINKI&list=..." --playlist

  Arayüzde pano takibi: Bir YouTube linkini kopyalayıp programa dönünce
  link otomatik olarak listeye eklenir ("Panodan yapıştır" butonu da var).

  3) Android: Termux'ta yukarıdaki Termux kurulumunu yapıp komut satırı
     kullanımıyla çalıştırın (önce bir kez: termux-setup-storage).

PLAYLIST: Her video ayrı bir MP3 olarak, playlist adıyla açılan klasöre
"001 - Başlık.mp3" biçiminde kaydedilir. Bir video hata verirse atlanır,
diğerleri devam eder.

Not: Yalnızca indirme hakkına sahip olduğunuz içerikler için kullanın
(kendi videolarınız, Creative Commons, telifsiz içerikler vb.).
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

try:
    import yt_dlp
except ImportError:
    yt_dlp = None


# ----------------------------------------------------------------------
# Çekirdek
# ----------------------------------------------------------------------
def default_dir():
    termux_music = os.path.expanduser("~/storage/shared/Music")
    if os.path.isdir(termux_music):
        return termux_music
    return os.path.join(os.path.expanduser("~"), "Music")


def is_youtube_url(s):
    from urllib.parse import urlparse
    s = s.strip()
    if not s.lower().startswith(("http://", "https://")):
        return False
    host = (urlparse(s).hostname or "").lower()
    return host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")


def read_url_file(path):
    urls = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                urls.append(line)
    return urls


def link_key(url):
    """Aynı videoyu farklı link biçimlerinde tanımak için kimlik üretir."""
    from urllib.parse import urlparse, parse_qs
    url = url.strip()
    u = urlparse(url)
    host = (u.hostname or "").lower()
    q = parse_qs(u.query)
    parts = [p for p in u.path.split("/") if p]
    if host == "youtu.be" and parts:
        return parts[0]
    if "playlist" in u.path and "list" in q:
        return "pl:" + q["list"][0]
    if "v" in q:
        return q["v"][0]
    if len(parts) > 1 and parts[0] in ("shorts", "embed", "live"):
        return parts[1]
    return url


HISTORY_FILE = os.path.join(os.path.expanduser("~"), ".youtube_mp3_gecmis.txt")


def load_history():
    """Daha önce başarıyla indirilen linklerin kimlikleri."""
    try:
        with open(HISTORY_FILE, encoding="utf-8") as f:
            return {l.strip() for l in f if l.strip()}
    except OSError:
        return set()


def save_history(key):
    try:
        with open(HISTORY_FILE, "a", encoding="utf-8") as f:
            f.write(key + "\n")
    except OSError:
        pass


def find_ffmpeg():
    """ffmpeg.exe / ffmpeg yolunu döndürür (klasör), bulamazsa None.
    Önce PATH, sonra programın klasörü ve bilinen kurulum yerleri aranır."""
    import glob
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    p = shutil.which("ffmpeg")
    if p:
        return os.path.dirname(p)
    here = os.path.dirname(os.path.abspath(__file__))
    extra = []
    if getattr(sys, "frozen", False):          # PyInstaller ile paketlenmişse
        extra = [os.path.dirname(sys.executable), getattr(sys, "_MEIPASS", here)]
    roots = extra + [here, os.path.join(here, "ffmpeg"), "C:\\ffmpeg", "C:\\Program Files\\ffmpeg",
             os.path.expanduser("~"), os.path.join(os.path.expanduser("~"), "Downloads"),
             os.path.join(os.path.expanduser("~"), "Desktop")]
    la = os.environ.get("LOCALAPPDATA")
    if la:   # winget ile kurulan ffmpeg (Gyan.FFmpeg)
        roots += [os.path.join(la, "Microsoft", "WinGet", "Links"),
                  os.path.join(la, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*")]
    for r in roots:
        for pat in (os.path.join(r, exe), os.path.join(r, "bin", exe),
                    os.path.join(r, "ffmpeg*", exe), os.path.join(r, "ffmpeg*", "bin", exe),
                    os.path.join(r, "ffmpeg*", "*", "bin", exe)):
            hits = glob.glob(pat)
            if hits:
                return os.path.dirname(hits[0])
    # Son çare: pip ile kurulan imageio-ffmpeg (ffmpeg.exe'yi paketinin içinde taşır)
    try:
        import imageio_ffmpeg
        src = imageio_ffmpeg.get_ffmpeg_exe()
        dst_dir = os.path.join(os.path.expanduser("~"), ".youtube_mp3_ffmpeg")
        dst = os.path.join(dst_dir, exe)
        if not os.path.exists(dst):
            os.makedirs(dst_dir, exist_ok=True)
            shutil.copy2(src, dst)
        return dst_dir
    except Exception:
        pass
    return None


def check_requirements():
    """Eksik varsa hata metni döndürür, yoksa None."""
    if yt_dlp is None:
        return ("yt-dlp bu Python'da bulunamadı. Çalışan Python: " + sys.executable +
                "\nKurmak için:  " + pip_install_cmd(["yt-dlp[default]"]))
    if not find_ffmpeg():
        return ("ffmpeg bulunamadı. En kolay çözüm: 'Otomatik kur' ya da 'Paket listesi...' "
                "düğmesi, ya da şu komut:\n" +
                pip_install_cmd(["imageio-ffmpeg"]) +
                "\n\n(Elle çözüm: ffmpeg.exe dosyasını youtube_mp3.py'nin yanına kopyalayın "
                "ya da PATH'e ekleyin.)")
    return None


# Ağ / kimlik doğrulama ayarları (arayüz ve komut satırı bunları doldurur)
NET = {"browser": "", "cookiefile": "", "nocert": False, "syscerts": False, "client": "",
       "auto": True}   # auto: önce çerezsiz (mweb,tv,web_safari), bot hatasında çerezle yeniden dene

SETTINGS_FILE = os.path.join(os.path.expanduser("~"), ".youtube_mp3_ayar.json")

# YouTube istemcisi (player_client) seçenekleri: (ekranda görünen ad, yt-dlp değeri)
CLIENTS = [
    ("Otomatik (varsayılan)", ""),
    ("tv + web_safari", "tv,web_safari"),
    ("mweb + tv + web_safari", "mweb,tv,web_safari"),
    ("android_vr", "android_vr"),
    ("tv_downgraded + web + android_vr", "tv_downgraded,web,android_vr"),
]


def load_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(d):
    cur = load_settings()
    cur.update(d)                      # başka ayarları (örn. gelişmiş mod) silme
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False)
    except OSError:
        pass

COOKIE_FILE = os.path.join(os.path.expanduser("~"), ".youtube_mp3_cookies.txt")
CA_BUNDLE = os.path.join(os.path.expanduser("~"), ".youtube_mp3_ca.pem")
BROWSERS = ("firefox", "edge", "chrome", "brave")


def build_ca_bundle(dirs=None):
    """Programın yanındaki .cer/.crt dosyalarını (MEB kök sertifikası) certifi ile birleştirip
    tek bir PEM dosyası yapar. Sertifika yoksa '' döner."""
    import glob
    import ssl
    if dirs is None:
        dirs = [os.path.dirname(os.path.abspath(__file__))]
        if getattr(sys, "frozen", False):
            dirs.append(os.path.dirname(sys.executable))
    pems = []
    for d in dirs:
        for pat in ("*.cer", "*.crt"):
            for f in glob.glob(os.path.join(d, pat)):
                try:
                    with open(f, "rb") as fh:
                        data = fh.read()
                    if b"BEGIN CERTIFICATE" in data:
                        pems.append(data.decode("ascii", "ignore").strip())
                    else:
                        pems.append(ssl.DER_cert_to_PEM_cert(data).strip())
                except Exception:
                    pass
    if not pems:
        return ""
    base = ""
    try:
        import certifi
        with open(certifi.where(), encoding="ascii", errors="ignore") as fh:
            base = fh.read()
    except Exception:
        pass
    try:
        with open(CA_BUNDLE, "w", encoding="ascii") as out:
            out.write(base + "\n" + "\n".join(pems) + "\n")
        return CA_BUNDLE
    except OSError:
        return ""


def net_opts(cookies=True, client=None):
    """yt-dlp'ye eklenecek çerez / sertifika / renk ayarları.
    cookies=False: çerez kullanma. client: None ise ayardaki istemci, '' ise yt-dlp varsayılanı."""
    o = {"no_color": True}
    if cookies:
        if NET["browser"]:
            o["cookiesfrombrowser"] = (NET["browser"],)
        if NET["cookiefile"]:
            o["cookiefile"] = NET["cookiefile"]
    cl = NET["client"] if client is None else client
    if cl:
        o["extractor_args"] = {"youtube": {"player_client": cl.split(",")}}
    if NET["nocert"]:
        o["nocheckcertificate"] = True
    elif NET["syscerts"]:
        o["compat_opts"] = {"no-certifi"}      # Windows sertifika deposunu kullan
        ca = build_ca_bundle()                  # yanda MEB .cer varsa onu da güvenilir say
        if ca:
            os.environ["SSL_CERT_FILE"] = ca
    return o


def ejs_ok():
    """YouTube JS çözücü paketi (yt-dlp-ejs) kurulu mu?"""
    try:
        import importlib
        import importlib.util
        importlib.invalidate_caches()
        return importlib.util.find_spec("yt_dlp_ejs") is not None
    except Exception:
        return False


def extra_bin_dirs():
    """PATH'te olmayabilecek ama programların (deno, ffmpeg...) bulunduğu klasörler:
    winget bağlantıları + pip'in Scripts klasörleri (pip install deno buraya kurar)."""
    dirs = []
    wl = winget_links()
    if wl:
        dirs.append(wl)
    try:
        import sysconfig
        cands = [sysconfig.get_path("scripts")]
        for scheme in ("nt_user", "posix_user", "osx_framework_user"):
            try:
                cands.append(sysconfig.get_path("scripts", scheme))
            except Exception:
                pass
        cands.append(os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "Scripts"))
        for c in cands:
            if c and os.path.isdir(c) and c not in dirs:
                dirs.append(c)
    except Exception:
        pass
    return dirs


def _path_with_extras():
    return os.pathsep.join([os.environ.get("PATH", "")] + extra_bin_dirs())


def deno_ok():
    return shutil.which("deno", path=_path_with_extras()) is not None


LOGIN_COOKIES = ("SID", "__Secure-1PSID", "__Secure-3PSID", "SAPISID", "LOGIN_INFO")


def cookie_file_info(path):
    """cookies.txt için (çerez sayısı, oturum çerezi var mı) döner; okunamazsa None."""
    try:
        n, login = 0, False
        with open(path, encoding="utf-8", errors="ignore") as fh:
            for l in fh:
                if not l.strip() or (l.startswith("#") and not l.startswith("#HttpOnly_")):
                    continue
                cols = l.rstrip("\n").split("\t")
                n += 1
                if len(cols) >= 6 and cols[5] in LOGIN_COOKIES:
                    login = True
        return n, login
    except OSError:
        return None


AUTO_CLIENT = "mweb,tv,web_safari"   # çerezsiz ilk denemede kullanılan istemciler (Deno ile okul ağında çalıştı)
BOT_MARKERS = ("not a bot", "sign in to confirm", "drm protected", "needs to be reloaded",
               "requested format is not available", "login required", "confirm your age")


def is_bot_error(raw):
    """Çerezle yeniden denemeye değer bir YouTube engeli mi?"""
    low = clean_err(raw).lower()
    return any(m in low for m in BOT_MARKERS)


def fallback_cookie_source():
    """Çerezli ikinci deneme için kullanılacak cookies.txt yolu ('' = yok).
    Sırayla: seçili çerez dosyası, daha önce alınmış dosya, ayarlı tarayıcı, Firefox."""
    for f in (NET["cookiefile"], COOKIE_FILE):
        if f and os.path.exists(f):
            info = cookie_file_info(f)
            if info and info[1]:
                return f
    if yt_dlp is None:
        return ""
    names = []
    if NET["browser"]:
        names.append(NET["browser"])
    if "firefox" not in names:
        names.append("firefox")
    try:
        export_cookies(names, COOKIE_FILE)
        return COOKIE_FILE
    except Exception:
        return ""


def net_summary(extra=None):
    """Hata ayıklama için: hangi çerez / sürüm / Deno ile çalışıldığını tek satırda özetler.
    extra: o denemede gerçekten kullanılan yt-dlp seçenekleri (yoksa genel ayarlar)."""
    cf = NET["cookiefile"] if extra is None else extra.get("cookiefile", "")
    br = NET["browser"] if extra is None else (extra.get("cookiesfrombrowser") or ("",))[0]
    if cf:
        info = cookie_file_info(cf)
        if info:
            ck = "dosya %s (%d çerez, oturum çerezi: %s)" % (
                os.path.basename(cf), info[0], "var" if info[1] else "YOK")
        else:
            ck = "dosya okunamadı: " + cf
    elif br:
        ck = "tarayıcıdan: " + br
    else:
        ck = "YOK"
    if extra is None:
        client = NET["client"] or "otomatik"
    else:
        pc = (extra.get("extractor_args") or {}).get("youtube", {}).get("player_client")
        client = ",".join(pc) if pc else "otomatik"
    try:
        ver = yt_dlp.version.__version__
    except Exception:
        ver = "?"
    return "Çerez: %s | yt-dlp %s | Deno: %s | JS çözücü (ejs): %s | istemci: %s | sertifika: %s" % (
        ck, ver, "var" if deno_ok() else "YOK", "var" if ejs_ok() else "YOK",
        client,
        "atlandı" if NET["nocert"] else ("sistem" if NET["syscerts"] else "varsayılan"))


def export_cookies(browsers, path=COOKIE_FILE):
    """Tarayıcı(lar)dan YouTube/Google çerezlerini okuyup cookies.txt olarak kaydeder.
    İlk başarılı tarayıcıda durur. (tarayıcı, çerez sayısı) döner; olmazsa RuntimeError."""
    if yt_dlp is None:
        raise RuntimeError("yt-dlp kurulu değil")
    errors = []
    for b in browsers:
        spec = (b,) if isinstance(b, str) else tuple(b)
        name = spec[0]
        try:
            opts = {"quiet": True, "no_warnings": True, "cookiesfrombrowser": spec,
                    "logger": _Logger(lambda m: None)}
            with yt_dlp.YoutubeDL(opts) as ydl:
                keep = []
                for c in ydl.cookiejar:      # yalnızca YouTube/Google çerezleri saklanır
                    d = c.domain.lstrip(".").lower()
                    if any(d == s or d.endswith("." + s) for s in ("youtube.com", "google.com")):
                        keep.append(c)
                if not keep:
                    errors.append(name + ": YouTube/Google çerezi yok (giriş yapılmamış olabilir)")
                    continue
                if not any(c.name in LOGIN_COOKIES for c in keep):
                    errors.append("%s: %d çerez var ama oturum (giriş) çerezi yok; çerezler şifreli "
                                  "olduğu için okunamadı ya da giriş yapılmamış" % (name, len(keep)))
                    continue
                out = yt_dlp.cookies.YoutubeDLCookieJar()
                for c in keep:
                    out.set_cookie(c)
                out.save(path, ignore_discard=True, ignore_expires=True)
                n = len(keep)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            return name, n
        except Exception as e:
            errors.append(name + ": " + clean_err(e).replace("\n", " ")[:120])
    raise RuntimeError("; ".join(errors) or "çerez alınamadı")


def clean_err(msg):
    """Hata metnindeki renk kodlarını (ESC[0;31m gibi) temizler."""
    return re.sub(r"\x1b\[[0-9;]*m", "", str(msg))


def friendly_err(msg):
    """Bilinen hataları anlaşılır Türkçe ipucuna çevirir."""
    m = clean_err(msg)
    low = m.lower()
    if "requested format is not available" in low:
        miss = []
        if not ejs_ok():
            miss.append("JS çözücü (yt-dlp-ejs) kurulu değil: 'Paket listesi...'nden yt-dlp'yi kurun "
                        "(komut: yt-dlp[default])")
        if not deno_ok():
            miss.append("Deno kurulu değil")
        return ("YouTube biçimleri çözülemedi. " + ("; ".join(miss) + ". " if miss else
                "Gerekli paketler görünüyor; yt-dlp'yi güncelleyip tekrar deneyin. ") +
                "(Ham hata: " + m[:120] + ")")
    if ("not a bot" in low or "sign in to confirm" in low) and NET["cookiefile"]:
        info = cookie_file_info(NET["cookiefile"])
        if info and not info[1]:
            return ("Çerez dosyasında giriş (oturum) çerezi yok, yani YouTube hesabınız kullanılamıyor. "
                    "Chrome çerezleri şifreli tuttuğu için okunamamış olabilir. Çözüm: 'Paket listesi...'nden "
                    "Firefox kurup YouTube'a giriş yapın, çerezi Firefox'tan alın; ya da Chrome'da "
                    "'Get cookies.txt LOCALLY' ile cookies.txt kaydedip 'cookies.txt seç...' ile gösterin. "
                    "Ayrıca yt-dlp'yi güncelleyin.")
    if ("not a bot" in low or "sign in to confirm" in low) and (NET["browser"] or NET["cookiefile"]):
        return (("" if deno_ok() else "Deno kurulu değil (YouTube artık bunu istiyor): "
                 "'Paket listesi...'nden Deno'yu kurun. ") +
                "YouTube yine bot doğrulaması istiyor; çerez kullanıldı ama kabul edilmedi. "
                "Çerezler eskimiş ya da oturum kapalı olabilir: aynı tarayıcıda YouTube'a giriş yapıp "
                "bir video açın, tarayıcıyı kapatın, 'Çerezleri tarayıcıdan al' düğmesine tekrar basın. "
                "Olmazsa 'Paket listesi...'nden yt-dlp'yi güncelleyin ve Deno'yu kurun.")
    if "not a bot" in low or "sign in to confirm" in low:
        return ("YouTube bot doğrulaması istiyor (bu ağın IP'si işaretli olabilir). "
                "Çerezsiz deneme: 'YouTube istemcisi' kutusundan başka bir seçenek deneyin; "
                "olmazsa alttaki 'Çerez' kutusundan Firefox seçin ya da cookies.txt gösterin. "
                "Başka bir ağda (telefon hotspot) çerezsiz çalışıyorsa sorun okul ağının IP'sidir.")
    if "certificate" in low or "ssl" in low:
        return ("Sertifika hatası: önce 'Windows/MEB sertifikasını kullan' kutusunu işaretleyin "
                "(MEB .cer dosyasını programın yanına koyun). Olmazsa 'Sertifikayı atla'.")
    return m


def winget_links():
    """winget'in kurduğu programların kısayol klasörü (PATH'e eklenmemiş olabilir)."""
    la = os.environ.get("LOCALAPPDATA", "")
    p = os.path.join(la, "Microsoft", "WinGet", "Links") if la else ""
    return p if p and os.path.isdir(p) else ""


def winget_ok():
    return shutil.which("winget") is not None


# Paket listesi penceresinde gösterilen kurulabilir paketler
PACKAGES = [
    {"name": "yt-dlp", "via": "pip", "id": "yt-dlp[default]", "mod": "yt_dlp", "default": True,
     "desc": "YouTube indirme motoru (zorunlu). İşaretlerseniz güncellenir."},
    {"name": "yt-dlp-ejs", "via": "pip", "id": "yt-dlp[default]", "mod": "yt_dlp_ejs",
     "default": True,
     "desc": "YouTube JS çözücüsü (zorunlu). Eksikse 'Requested format is not available' hatası çıkar."},
    {"name": "ffmpeg", "via": "pip", "id": "imageio-ffmpeg", "mod": "imageio_ffmpeg",
     "ff": True, "default": True,
     "desc": "MP3 dönüştürme (zorunlu). pip ile, yönetici izni gerekmez."},
    {"name": "ffmpeg", "via": "winget", "id": "Gyan.FFmpeg", "ff": True,
     "desc": "MP3 dönüştürme (zorunlu). pip'tekiyle aynı iş, biri yeter."},
    {"name": "Deno", "via": "pip", "id": "deno", "bin": "deno",
     "desc": "yt-dlp'nin YouTube için istediği JavaScript ortamı (önerilir). pip ile, winget/yönetici "
             "gerekmez (~45 MB indirir)."},
    {"name": "Deno", "via": "winget", "id": "DenoLand.Deno", "bin": "deno",
     "desc": "Aynısı winget ile (bilgisayarda winget yoksa üstteki pip'li olanı kullanın)."},
    {"name": "Firefox", "via": "winget", "id": "Mozilla.Firefox",
     "files": [r"%ProgramFiles%\Mozilla Firefox\firefox.exe",
               r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe",
               r"%LocalAppData%\Mozilla Firefox\firefox.exe"],
     "desc": "Çerezleri okutabilen tarayıcı (Chrome'da çalışmaz). Kurunca YouTube'a giriş yapın."},
    {"name": "pygame-ce", "via": "pip", "id": "pygame-ce", "mod": "pygame",
     "desc": "Program içi müzik çalar (isteğe bağlı). Python 3.14'te 'pygame' kurulmaz, bu kurulur."},
]


def pkg_installed(p):
    """Paket bu bilgisayarda kurulu mu?"""
    import importlib
    import importlib.util
    importlib.invalidate_caches()
    if p.get("ff"):
        return find_ffmpeg() is not None
    if p.get("mod"):
        try:
            return importlib.util.find_spec(p["mod"]) is not None
        except Exception:
            return False
    if p.get("bin"):
        return shutil.which(p["bin"], path=_path_with_extras()) is not None
    if p.get("files"):
        return any(os.path.exists(os.path.expandvars(f)) for f in p["files"])
    return False


def build_install_cmd(pkgs):
    """Seçilen paketler için tek satırlık komut: pip'ler birleşir, winget'ler ayrı çalışır."""
    parts = []
    pips = list(dict.fromkeys(p["id"] for p in pkgs if p["via"] == "pip"))   # tekrarları at
    if pips:
        parts.append(pip_install_cmd(pips))
    for p in pkgs:
        if p["via"] == "winget":
            parts.append("winget install -e --id " + p["id"] +
                         " --accept-source-agreements --accept-package-agreements")
    return (" & " if os.name == "nt" else " ; ").join(parts)


def pip_install_cmd(pkgs=("yt-dlp",)):
    """Çalışan Python için pip kurulum komutu (tırnaklı, kopyala-yapıştır hazır)."""
    py = "py" if getattr(sys, "frozen", False) else '"' + sys.executable + '"'
    return py + " -m pip install -U " + " ".join(pkgs)


def open_terminal(command=None):
    """Yeni bir komut penceresi açar. command verilirse onu çalıştırır ve pencereyi açık tutar."""
    if os.name == "nt":
        if command:
            line = ('cmd.exe /k "' + command + ' & echo. & echo Islem bitti. '
                    'Bu pencereyi kapatabilirsiniz."')
        else:
            line = "cmd.exe /k"
        subprocess.Popen(line, creationflags=subprocess.CREATE_NEW_CONSOLE)
        return
    if sys.platform == "darwin":
        script = command or ""
        subprocess.Popen(["osascript", "-e",
                          'tell application "Terminal" to do script "' +
                          script.replace("\\", "\\\\").replace('"', '\\"') + '"',
                          "-e", 'tell application "Terminal" to activate'])
        return
    shell_cmd = (command + "; echo; read -p 'Bitti, Enter...' _") if command else "exec bash"
    for term in (["x-terminal-emulator", "-e"], ["gnome-terminal", "--"],
                 ["konsole", "-e"], ["xterm", "-e"]):
        if shutil.which(term[0]):
            subprocess.Popen(term + ["bash", "-c", shell_cmd])
            return
    raise RuntimeError("Terminal bulunamadı. Komutu kopyalayıp kendi terminalinize yapıştırın.")


def is_playlist_link(url, force_playlist=False):
    return force_playlist or "playlist?list=" in url


def fmt_duration(sec):
    """Saniyeyi 3:45 ya da 1:02:03 biçimine çevirir."""
    if not sec:
        return ""
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fetch_info(url, force_playlist=False):
    """Video/playlist başlığını indirmeden öğrenir.
    Dönen sözlük: {"title", "duration", "count", "playlist"}"""
    pl = is_playlist_link(url, force_playlist)
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": not pl,
        "extract_flat": "in_playlist",   # playlist'te her videoyu açmadan hızlı oku
        "socket_timeout": 15,
        "ignore_no_formats_error": True,   # biçim çözülemese de başlığı göster
    }
    def extract(extra):
        o = dict(opts)
        o.update(extra)
        with yt_dlp.YoutubeDL(o) as ydl:
            return ydl.extract_info(url, download=False)

    if NET["auto"]:
        try:
            info = extract(net_opts(cookies=False, client=NET["client"] or AUTO_CLIENT))
        except Exception as e:
            fb = fallback_cookie_source() if is_bot_error(e) else ""
            if not fb:
                raise
            second = net_opts(cookies=False,
                              client="" if NET["client"] in ("", AUTO_CLIENT) else NET["client"])
            second["cookiefile"] = fb
            info = extract(second)
    else:
        info = extract(net_opts())
    if not info:
        raise ValueError("bilgi alınamadı")
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        return {"title": info.get("title") or "Playlist", "duration": None,
                "count": len(entries), "playlist": True}
    return {"title": info.get("title") or url, "duration": info.get("duration"),
            "count": 1, "playlist": False}


class _Logger:
    def __init__(self, log, raws=None):
        self.log = log
        self.raws = raws

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        if self.raws is not None:
            self.raws.append(clean_err(msg))
        self.log("HATA: " + friendly_err(msg))


def run(urls, out_dir, quality="192", force_playlist=False,
        progress=lambda pct, text: None, log=print, stop_event=None,
        on_file=None, on_url_done=None):
    """URL listesini sırayla MP3'e çevirir. (başarılı, hatalı) sayısı döner."""
    os.makedirs(out_dir, exist_ok=True)
    total_urls = len(urls)
    state = {"ui": 0, "ok": 0, "fail": 0, "seen": set()}

    def hook(d):
        if stop_event is not None and stop_event.is_set():
            raise yt_dlp.utils.DownloadCancelled("Kullanıcı durdurdu")
        info = d.get("info_dict") or {}
        idx = info.get("playlist_index") or 1
        n = info.get("n_entries") or info.get("playlist_count") or 1
        title = info.get("title") or ""
        frac = 0.0
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                frac = d["downloaded_bytes"] / total * 0.9
            text = f"[{idx}/{n}] İndiriliyor: {title}"
        else:  # finished
            frac = 0.95
            text = f"[{idx}/{n}] MP3'e dönüştürülüyor: {title}"
        overall = (state["ui"] + ((idx - 1) + frac) / n) / total_urls * 100
        progress(min(overall, 100), text)

    def post_hook(d):
        if d.get("status") == "finished":
            info = d.get("info_dict") or {}
            if d.get("postprocessor") == "ExtractAudio":
                key = (info.get("id"), info.get("playlist_index"), info.get("title"))
                if key in state["seen"]:      # aynı video için kanca iki kez çağrılabiliyor
                    return
                state["seen"].add(key)
                state["ok"] += 1
                log("Tamam: " + str(info.get("title", "")))
                path = info.get("filepath") or info.get("_filename") or ""
                if path and not path.lower().endswith(".mp3"):
                    path = os.path.splitext(path)[0] + ".mp3"
                if on_file and path and os.path.exists(path):
                    on_file(path)

    for ui, url in enumerate(urls):
        if stop_event is not None and stop_event.is_set():
            break
        state["ui"] = ui
        is_playlist = force_playlist or "playlist?list=" in url
        if is_playlist:
            tmpl = os.path.join(out_dir, "%(playlist_title)s",
                                "%(playlist_index)03d - %(title)s.%(ext)s")
        else:
            tmpl = os.path.join(out_dir, "%(title)s.%(ext)s")

        base_opts = {
            "format": "bestaudio/best",
            "outtmpl": tmpl,
            "noplaylist": not is_playlist,
            "ignoreerrors": True,          # bir video hata verirse sıradakine geç
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": str(quality),
            }],
            "ffmpeg_location": find_ffmpeg(),
            "progress_hooks": [hook],
            "postprocessor_hooks": [post_hook],
            "quiet": True,
            "no_warnings": True,
            "socket_timeout": 30,          # ağ takılırsa sonsuza kadar beklemesin
        }
        log(f"--- ({ui + 1}/{total_urls}) {url}")

        def attempt(extra, note):
            """Tek deneme. (hata satırları, ham hata metni, istisna) döner; hataları state'e işlemez."""
            lines, raws = [], []
            opts = dict(base_opts)
            opts["logger"] = _Logger(lines.append, raws)
            opts.update(extra)
            log("Bilgi: " + note + net_summary(extra))
            exc = None
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.download([url])
            except yt_dlp.utils.DownloadCancelled:
                raise
            except Exception as e:
                exc = e
                lines.append("HATA: " + friendly_err(e))
                raws.append(clean_err(e))
            return lines, raws, exc

        fail_before = state["fail"]
        ok_before = state["ok"]
        try:
            fb = fallback_cookie_source() if NET["auto"] else ""
            if NET["auto"]:
                first = net_opts(cookies=False, client=NET["client"] or AUTO_CLIENT)
                note = "1. deneme (çerezsiz) — "
            else:
                first = net_opts()
                note = ""
            lines, raws, exc = attempt(first, note)
            if (NET["auto"] and fb and state["ok"] == ok_before and
                    any(is_bot_error(r) for r in raws)):
                log("Bilgi: çerezsiz deneme olmadı (%s); çerezle yeniden deneniyor..." %
                    (raws[0][:80] if raws else "?"))
                second = net_opts(cookies=False,
                                  client="" if NET["client"] in ("", AUTO_CLIENT) else NET["client"])
                second["cookiefile"] = fb
                lines, raws, exc = attempt(second, "2. deneme (çerezli) — ")
            for ln in lines:
                log(ln)
            state["fail"] += len(lines)
        except yt_dlp.utils.DownloadCancelled:
            log("Durduruldu.")
            break
        if on_url_done and state["fail"] == fail_before:
            on_url_done(url)  # bu link hatasız tamamlandı

    progress(100, "Bitti")
    return state["ok"], state["fail"]


# ----------------------------------------------------------------------
# Komut satırı
# ----------------------------------------------------------------------
def cli(args):
    err = check_requirements()
    if err:
        print(err)
        return 1

    urls = list(args.urls)
    if args.file:
        urls += read_url_file(args.file)
    if not urls:
        print("İndirilecek bağlantı yok.")
        return 1

    def progress(pct, text):
        sys.stdout.write(f"\r{pct:5.1f}%  {text[:70]:<70}")
        sys.stdout.flush()

    def log(msg):
        sys.stdout.write("\r" + " " * 80 + "\r" + msg + "\n")

    ok, fail = run(urls, os.path.expanduser(args.out), args.quality,
                   args.playlist, progress, log)
    print(f"\nBitti. Başarılı: {ok}  Hatalı: {fail}  Klasör: {args.out}")
    return 0 if fail == 0 else 2


# ----------------------------------------------------------------------
# Arayüz
# ----------------------------------------------------------------------
def gui():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox

    root = tk.Tk()
    root.title("YouTube → MP3")

    # Pencere boyutu ekrana göre ayarlanır (laptop ekranına sığsın diye)
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.minsize(480, 360)

    # Kaydırılabilir ana alan: içerik pencereden uzunsa sağda kaydırma çubuğu çıkar
    outer = ttk.Frame(root)
    outer.pack(fill="both", expand=True)
    canvas = tk.Canvas(outer, highlightthickness=0)
    vsb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=vsb.set)
    vsb.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)
    frm = ttk.Frame(canvas, padding=10)
    frm_id = canvas.create_window((0, 0), window=frm, anchor="nw")
    frm.columnconfigure(0, weight=1)

    def fit_canvas(_e=None):
        canvas.itemconfigure(frm_id, width=canvas.winfo_width(),
                             height=max(canvas.winfo_height(), frm.winfo_reqheight()))
        canvas.configure(scrollregion=canvas.bbox("all"))

    canvas.bind("<Configure>", fit_canvas)
    frm.bind("<Configure>", fit_canvas)

    def on_wheel(e):
        # liste / metin kutusu kendi kaydırmasını yapar, sayfayı kaydırma
        if isinstance(e.widget, (tk.Listbox, tk.Text, ttk.Treeview)):
            return
        if frm.winfo_reqheight() <= canvas.winfo_height():
            return
        num = getattr(e, "num", 0)
        d = -1 if num == 4 else 1 if num == 5 else (-1 if e.delta > 0 else 1)
        canvas.yview_scroll(d * 3, "units")

    root.bind_all("<MouseWheel>", on_wheel)
    root.bind_all("<Button-4>", on_wheel)
    root.bind_all("<Button-5>", on_wheel)

    # ---- Üst bölüm: solda bağlantılar + başlıklar | ortada butonlar | sağda durum + sonuç ----
    top = ttk.Frame(frm)
    top.grid(row=0, column=0, columnspan=2, sticky="nsew")
    top.columnconfigure(0, weight=1, uniform="cols")
    top.columnconfigure(2, weight=1, uniform="cols")
    top.rowconfigure(0, weight=1)
    frm.rowconfigure(0, weight=1)

    left_f = ttk.Frame(top)
    left_f.grid(row=0, column=0, sticky="nsew")
    left_f.columnconfigure(0, weight=1)
    left_f.rowconfigure(2, weight=1)
    mid_f = ttk.Frame(top)
    mid_f.grid(row=0, column=1, sticky="n", padx=10)
    right_f = ttk.Frame(top)
    right_f.grid(row=0, column=2, sticky="nsew")
    right_f.columnconfigure(0, weight=1)
    right_f.rowconfigure(3, weight=1)

    ttk.Label(left_f, text="Bağlantılar (her satıra bir link):").grid(row=0, column=0, sticky="w")
    urls_box = tk.Text(left_f, height=3, width=30, wrap="none")
    urls_box.grid(row=1, column=0, sticky="we", pady=4)

    # --- Linklerin altında: video / playlist başlıkları ---
    info_tree = ttk.Treeview(left_f, columns=("title", "dur"), show="headings",
                             height=4, selectmode="extended")
    info_tree.heading("title", text="Başlık (indirilecekler)")
    info_tree.heading("dur", text="Süre")
    info_tree.column("title", width=170, stretch=True)
    info_tree.column("dur", width=55, anchor="e", stretch=False)
    info_tree.grid(row=2, column=0, sticky="nsew")

    info_cache = {}                    # (link, playlist_mi) -> sözlük | "loading" | "error"
    info_errors = {}                   # key -> gerçek hata metni
    lookup_gate = threading.Semaphore(3)  # aynı anda en fazla 3 sorgu
    refresh_job = {"id": None}

    def current_links():
        return [l.strip() for l in urls_box.get("1.0", "end").splitlines()
                if l.strip() and not l.strip().startswith("#")]

    row_full = {}                      # satır no -> kopyalanacak tam metin

    def render_info():
        info_tree.delete(*info_tree.get_children())
        row_full.clear()
        for i, link in enumerate(current_links()):
            v = info_cache.get((link, is_playlist_link(link, pl_var.get())))
            dur = ""
            full = None
            if v is None or v == "loading":
                title = "Başlık alınıyor..."
            elif v == "error":
                _e = info_errors.get((link, is_playlist_link(link, pl_var.get())), "")
                title = "(başlık alınamadı: " + _e + ")  " + link
                # "Link:" öneki: pano izleyici bunu YouTube bağlantısı sanıp listeye eklemesin
                full = "Başlık alınamadı: " + _e + "\nLink: " + link + "\n" + net_summary()
            elif v["playlist"]:
                title = f"[Playlist] {v['title']}  —  {v['count']} video"
            else:
                title = v["title"]
                dur = fmt_duration(v["duration"])
            info_tree.insert("", "end", iid=str(i), values=(title, dur))
            row_full[str(i)] = full or title

    def copy_info(_e=None, everything=False):
        sel = [] if everything else list(info_tree.selection())
        ids = sel or sorted(row_full, key=int)
        txt = "\n\n".join(row_full[i] for i in ids if i in row_full)
        if not txt:
            return "break"
        root.clipboard_clear()
        root.clipboard_append(txt)
        status.set("Panoya kopyalandı:\n" + txt[:400])
        return "break"

    info_menu = tk.Menu(info_tree, tearoff=0)
    info_menu.add_command(label="Seçili satırı kopyala (hata dahil)", command=copy_info)
    info_menu.add_command(label="Tümünü kopyala", command=lambda: copy_info(everything=True))

    def info_popup(e):
        iid = info_tree.identify_row(e.y)
        if iid:
            info_tree.selection_set(iid)
        info_menu.tk_popup(e.x_root, e.y_root)

    info_tree.bind("<Control-c>", copy_info)
    info_tree.bind("<Control-C>", copy_info)
    info_tree.bind("<Double-Button-1>", copy_info)
    info_tree.bind("<Button-3>", info_popup)

    def info_done(key, result):
        info_cache[key] = result
        render_info()
        if result == "error":      # tam hata + tanı satırı: durum alanında seçilip kopyalanabilir
            status.set("Başlık alınamadı: " + info_errors.get(key, "") + "\n" + net_summary())

    def lookup(key):
        url, pl = key
        with lookup_gate:
            try:
                if yt_dlp is None:
                    raise RuntimeError("yt_dlp bu Python'da bulunamadı: " + sys.executable)
                result = fetch_info(url, pl)
            except Exception as _ex:
                try:
                    import traceback
                    traceback.print_exc()
                except Exception:
                    pass
                info_errors[key] = friendly_err(_ex).replace("\n", " ")[:300]
                result = "error"
        try:
            root.after(0, lambda: info_done(key, result))
        except Exception:  # pencere kapanmış olabilir
            pass

    def refresh_titles():
        refresh_job["id"] = None
        if yt_dlp is not None:
            for link in current_links():
                key = (link, is_playlist_link(link, pl_var.get()))
                if key not in info_cache:
                    info_cache[key] = "loading"
                    threading.Thread(target=lookup, args=(key,), daemon=True).start()
        else:
            for link in current_links():
                info_cache.setdefault((link, is_playlist_link(link, pl_var.get())), "error")
        render_info()

    def schedule_refresh(*_):
        if refresh_job["id"] is not None:
            root.after_cancel(refresh_job["id"])
        refresh_job["id"] = root.after(500, refresh_titles)

    def on_text_modified(_event=None):
        if urls_box.edit_modified():
            urls_box.edit_modified(False)
            schedule_refresh()
            try:
                update_ready()
            except NameError:  # arayüz henüz tamamlanmadı
                pass

    urls_box.bind("<<Modified>>", on_text_modified)

    def load_file():
        p = filedialog.askopenfilename(filetypes=[("Metin dosyası", "*.txt"), ("Tümü", "*.*")])
        if p:
            try:
                urls_box.insert("end", "\n".join(read_url_file(p)) + "\n")
            except Exception as e:
                messagebox.showerror("Hata", str(e))

    # --- Pano (clipboard) takibi ---
    seen_links = set()  # otomatik eklenen/gösterilen linkler (silinen tekrar eklenmesin)
    watch_var = tk.BooleanVar(value=True)  # panoyu otomatik izle
    auto_dl_var = tk.BooleanVar(value=True)  # yeni link gelince otomatik indir
    downloaded = load_history()   # daha önce indirilenlerin kimlikleri (kalıcı)
    auto_tried = set()            # bu oturumda otomatik denenenler (hatalıda döngüyü önler)
    startup = {"pending": True,   # açılışta çerezler okunana kadar pano/otomatik indirme bekler
               "block_auto": False}
    clip_state = {"last": None}   # en son işlenen pano içeriği

    def on_auto_toggle():
        if auto_dl_var.get():
            watch_var.set(True)   # otomatik indirme için pano izlenmeli

    def clipboard_links():
        try:
            text = root.clipboard_get()
        except tk.TclError:  # pano boş ya da metin değil
            return []
        return [l.strip() for l in text.splitlines() if is_youtube_url(l.strip())]

    def add_links(links):
        existing = set(urls_box.get("1.0", "end").split())
        added = 0
        for l in links:
            if l not in existing:
                urls_box.insert("end", l + "\n")
                existing.add(l)
                added += 1
        return added

    def paste_clicked():
        links = clipboard_links()
        if not links:
            messagebox.showinfo("Pano", "Panoda YouTube bağlantısı bulunamadı.")
            return
        seen_links.update(links)
        add_links(links)

    def auto_paste(_event=None):
        if _event is not None and _event.widget is not root:
            return
        if startup["pending"]:
            return
        if not watch_var.get():
            return
        links = clipboard_links()
        if not links:
            clip_state["last"] = None     # pano başka içeriğe geçti; aynı link yine kopyalanırsa işlenir
            return
        sig = "\n".join(links)
        if sig == clip_state["last"]:     # aynı pano içeriği zaten işlendi
            return
        clip_state["last"] = sig
        for l in links:
            auto_tried.discard(link_key(l))   # yeniden kopyalanan link tekrar denenebilsin
        dup = [l for l in links if link_key(l) in downloaded]
        first_run = not clip_state.get("seen_any")
        clip_state["seen_any"] = True
        if auto_dl_var.get() and not run_state["running"]:
            # önceki indirilmiş (listede kalmış) linkleri temizle; yenilere dokunma
            fresh = {link_key(l) for l in links}
            for old in current_links():
                k = link_key(old)
                if k in downloaded and k not in fresh:
                    remove_link(old)
        if auto_dl_var.get() and first_run and dup and len(dup) == len(links):
            # program açılışında panoda kalmış, zaten indirilmiş link: listeye hiç ekleme
            msg = "Panodaki bağlantı daha önce indirilmiş, listeye eklenmedi."
            add_log(msg)
            status.set(msg)
            return
        add_links(links)                  # indirilmişler de listeye girer (elle indirilebilsin)
        if auto_dl_var.get() and dup:
            msg = (f"{len(dup)} bağlantı daha önce indirilmiş, otomatik atlandı. "
                   "Yine de indirmek için 'MP3'e Dönüştür' düğmesine basın.")
            add_log(msg)
            status.set(msg)
        else:
            status.set(f"Panodan {len(links)} YouTube bağlantısı eklendi.")
        maybe_auto_start()

    row2 = ttk.Frame(frm)
    row2.grid(row=1, column=0, sticky="w", pady=(8, 2))
    load_btn = ttk.Button(row2, text="Dosyadan yükle (.txt)", command=load_file)
    load_btn.pack(side="left", padx=(0, 6))
    paste_btn = ttk.Button(row2, text="Panodan yapıştır", command=paste_clicked)
    paste_btn.pack(side="left", padx=(0, 6))

    def clear_links():
        urls_box.delete("1.0", "end")

    def remove_link(url):
        """Tamamlanan linki listeden çıkarır (yeni eklenenlere dokunmaz)."""
        lines = urls_box.get("1.0", "end").splitlines()
        for i, l in enumerate(lines):
            if l.strip() == url:
                urls_box.delete(f"{i + 1}.0", f"{i + 2}.0")
                break

    ttk.Button(row2, text="Listeyi temizle", command=clear_links).pack(side="left")
    ttk.Checkbutton(row2, text="Panoyu izle", variable=watch_var).pack(side="left", padx=10)
    ttk.Checkbutton(row2, text="Otomatik indir", variable=auto_dl_var,
                    command=on_auto_toggle).pack(side="left")

    ttk.Label(frm, text="Kayıt klasörü:").grid(row=2, column=0, sticky="w", pady=(6, 0))
    dir_var = tk.StringVar(value=default_dir())
    ttk.Entry(frm, textvariable=dir_var).grid(row=3, column=0, sticky="we", pady=2)

    def pick_dir():
        d = filedialog.askdirectory(initialdir=dir_var.get())
        if d:
            dir_var.set(d)

    ttk.Button(frm, text="Seç...", command=pick_dir).grid(row=3, column=1, padx=(6, 0))

    opt = ttk.Frame(frm)
    opt.grid(row=4, column=0, columnspan=2, sticky="we", pady=6)
    ttk.Label(opt, text="Kalite (kbps):").pack(side="left")
    q_var = tk.StringVar(value="192")
    ttk.Combobox(opt, textvariable=q_var, values=["128", "192", "256", "320"],
                 width=6, state="readonly").pack(side="left", padx=6)
    pl_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(opt, text="Watch linkindeki playlist'in tamamını indir",
                    variable=pl_var, command=schedule_refresh).pack(side="left", padx=12)

    sq = tk.Frame(mid_f, width=96, height=96)      # kare alan
    sq.grid(row=0, column=0)
    sq.pack_propagate(False)
    start_btn = tk.Button(sq, text="MP3'e\nDönüştür", font=("Segoe UI", 10, "bold"),
                          bd=2, cursor="hand2")
    start_btn.pack(fill="both", expand=True)
    idle_bg, idle_fg = start_btn.cget("bg"), start_btn.cget("fg")
    stop_btn = ttk.Button(mid_f, text="Durdur", state="disabled")
    stop_btn.grid(row=1, column=0, sticky="we", pady=(10, 0), ipady=8)

    run_state = {"running": False}

    def update_ready(*_):
        """Listede bağlantı varsa ve indirme sürmüyorsa buton yeşil olur."""
        if current_links() and not run_state["running"]:
            start_btn.configure(bg="#2e9e44", fg="white",
                                activebackground="#27863a", activeforeground="white")
        else:
            start_btn.configure(bg=idle_bg, fg=idle_fg,
                                activebackground=idle_bg, activeforeground=idle_fg)

    update_ready()

    status = tk.StringVar(value="Hazır.")
    log_box = tk.Text(right_f, height=4, width=30, wrap="word", state="disabled")
    log_box.grid(row=3, column=0, sticky="nsew")

    def clear_log():
        log_box.configure(state="normal")
        log_box.delete("1.0", "end")
        log_box.configure(state="disabled")

    srow = ttk.Frame(right_f)
    srow.grid(row=0, column=0, sticky="we")
    srow.columnconfigure(0, weight=1)

    # Durum metni: seçilebilir / kopyalanabilir (salt okunur Text)
    status_box = tk.Text(srow, height=5, width=24, wrap="word", relief="flat",
                         bg=root.cget("bg"), highlightthickness=0, cursor="xterm")
    status_box.grid(row=0, column=0, sticky="we")

    def sync_status(*_):
        status_box.delete("1.0", "end")
        status_box.insert("1.0", status.get())

    def status_key(e):
        # Ctrl+C / Ctrl+A / gezinme tuşlarına izin ver, yazmayı engelle
        if (e.state & 0x4) and e.keysym.lower() in ("c", "a"):
            return None
        if e.keysym in ("Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next"):
            return None
        return "break"

    def status_select_all(_e=None):
        status_box.tag_add("sel", "1.0", "end-1c")
        return "break"

    def status_copy_sel(_e=None):
        try:
            txt = status_box.get("sel.first", "sel.last")
        except tk.TclError:
            txt = status_box.get("1.0", "end-1c")
        root.clipboard_clear()
        root.clipboard_append(txt)
        return "break"

    status_box.bind("<Key>", status_key)
    status_box.bind("<Control-a>", status_select_all)
    status_box.bind("<Control-A>", status_select_all)
    status_box.bind("<Button-1>", lambda e: status_box.focus_set(), add="+")
    status_menu = tk.Menu(status_box, tearoff=0)
    status_menu.add_command(label="Kopyala", command=status_copy_sel)
    status_menu.add_command(label="Tümünü seç", command=status_select_all)
    status_box.bind("<Button-3>", lambda e: status_menu.tk_popup(e.x_root, e.y_root))
    status.trace_add("write", sync_status)
    sync_status()

    ttk.Button(srow, text="Temizle", command=clear_log).grid(row=0, column=1, sticky="ne")

    # --- Kurulum yardımcı butonları: komutu kopyala / CMD aç / otomatik kur ---
    def wanted_pkgs():
        pk = []
        if yt_dlp is None or not ejs_ok():
            pk.append("yt-dlp[default]")
        if not find_ffmpeg():
            pk.append("imageio-ffmpeg")
        if pg is None:      # pygame yoksa onu da kur (pg aşağıda tanımlanır)
            pk.append("pygame-ce")
        return pk or ["yt-dlp[default]"]   # hepsi tamamsa yt-dlp'yi güncelle

    def fix_command():
        return pip_install_cmd(wanted_pkgs())

    def copy_fix_cmd():
        cmd = fix_command()
        root.clipboard_clear()
        root.clipboard_append(cmd)
        status.set("Komut panoya kopyalandı:\n" + cmd)

    def open_cmd():
        try:
            open_terminal()
        except Exception as ex:
            messagebox.showerror("CMD açılamadı", str(ex))

    def install_poll(tries=0):
        """Kurulum penceresi sürerken yt-dlp gelince arayüzü kendiliğinden hazırla."""
        global yt_dlp
        import importlib
        importlib.invalidate_caches()
        if yt_dlp is None:
            try:
                import importlib
                importlib.invalidate_caches()
                yt_dlp = importlib.import_module("yt_dlp")
            except Exception:
                yt_dlp = None
        if yt_dlp is not None and find_ffmpeg():
            status.set("yt-dlp ve ffmpeg hazır. (pygame kurulduysa müzik çalar için programı yeniden açın.)")
            for k in [k for k, v in info_cache.items() if v == "error"]:
                info_cache.pop(k, None)
            info_errors.clear()
            refresh_titles()
            return
        if tries < 150:   # ~5 dakika boyunca 2 sn'de bir dene
            root.after(2000, lambda: install_poll(tries + 1))

    def launch_install(cmd):
        """Komutu yeni bir komut penceresinde çalıştırır; bitince arayüzü hazırlar."""
        try:
            open_terminal(cmd)
        except Exception as ex:
            messagebox.showerror("Çalıştırılamadı", str(ex))
            return False
        status.set("Kurulum penceresi açıldı. Bitince burası otomatik hazır olur.")
        install_poll()
        return True

    def run_install():
        cmd = fix_command()
        if not messagebox.askyesno(
                "Otomatik kur",
                "Bir komut penceresi açılıp şu komut çalıştırılacak:\n\n" + cmd +
                "\n\nDevam edilsin mi?"):
            return
        launch_install(cmd)

    # --- Paket listesi penceresi: işaretle, tek tıkla kur (pip / winget) ---
    pkg_win = {"w": None}

    def open_pkg_dialog():
        if pkg_win["w"] is not None and pkg_win["w"].winfo_exists():
            pkg_win["w"].lift()
            pkg_win["w"].focus_force()
            return
        win = tk.Toplevel(root)
        pkg_win["w"] = win
        win.title("Paket kurulumu")
        win.transient(root)
        win.geometry("+%d+%d" % (root.winfo_rootx() + 30, root.winfo_rooty() + 30))
        win.columnconfigure(0, weight=1)
        win.rowconfigure(1, weight=1)
        ttk.Label(win, text="Kurmak istediklerinizi işaretleyin (satıra tıklayın):").grid(
            row=0, column=0, sticky="w", padx=10, pady=(10, 4))

        tv = ttk.Treeview(win, columns=("sel", "name", "via", "state", "desc"),
                          show="headings", height=len(PACKAGES), selectmode="none")
        for col, text, w, anchor, stretch in (
                ("sel", "", 30, "center", False), ("name", "Paket", 80, "w", False),
                ("via", "Yöntem", 60, "w", False), ("state", "Durum", 80, "w", False),
                ("desc", "Açıklama", 430, "w", True)):
            tv.heading(col, text=text)
            tv.column(col, width=w, anchor=anchor, stretch=stretch)
        tv.grid(row=1, column=0, sticky="nsew", padx=10)

        checks, states = {}, {}
        cmd_var = tk.StringVar()

        def box(on):
            return "\u2611" if on else "\u2610"

        def selected():
            return [PACKAGES[i] for i in range(len(PACKAGES)) if checks.get(i)]

        def update_cmd():
            s = selected()
            cmd_var.set(build_install_cmd(s))
            install_btn.configure(state="normal" if s else "disabled")
            copy_btn.configure(state="normal" if s else "disabled")

        def refresh(first=False):
            if not win.winfo_exists():
                return
            has_winget = winget_ok()
            for i, p in enumerate(PACKAGES):
                if pkg_installed(p):
                    st = "Kurulu"
                elif p["via"] == "winget" and not has_winget:
                    st = "winget yok"
                else:
                    st = "Eksik"
                if first:
                    checks[i] = st == "Eksik" and bool(p.get("default"))
                elif states.get(i) == "Eksik" and st == "Kurulu":
                    checks[i] = False        # yeni kurulduysa işareti kaldır
                if st == "winget yok":
                    checks[i] = False
                states[i] = st
                tv.item(str(i), values=(box(checks[i]), p["name"], p["via"], st, p["desc"]))
            update_cmd()

        for i, p in enumerate(PACKAGES):
            tv.insert("", "end", iid=str(i), values=("", p["name"], p["via"], "", p["desc"]))

        def on_click(e):
            iid = tv.identify_row(e.y)
            if not iid or tv.identify_region(e.x, e.y) != "cell":
                return
            i = int(iid)
            if states.get(i) == "winget yok":
                messagebox.showinfo(
                    "winget bulunamadı",
                    "Bu bilgisayarda winget yok (ya da yönetici engelledi).\n"
                    "Aynı işi yapan pip seçeneğini kullanın.", parent=win)
                return
            checks[i] = not checks.get(i)
            tv.item(iid, values=(box(checks[i]),) + tuple(tv.item(iid, "values")[1:]))
            update_cmd()

        tv.bind("<Button-1>", on_click)

        ttk.Label(win, text="Çalıştırılacak komut (seçip kopyalayabilirsiniz):").grid(
            row=2, column=0, sticky="w", padx=10, pady=(10, 2))
        ttk.Entry(win, textvariable=cmd_var, state="readonly").grid(
            row=3, column=0, sticky="we", padx=10)

        tok = {"v": 0}

        def watch(n=0, my=None):
            """Kurulum penceresi sürerken listeyi 3 sn'de bir yeniler (~5 dk)."""
            if my is None:
                tok["v"] += 1
                my = tok["v"]
            if my != tok["v"] or not win.winfo_exists():
                return
            refresh()
            if n < 100:
                win.after(3000, lambda: watch(n + 1, my))

        def do_install():
            s = selected()
            if not s:
                return
            cmd = build_install_cmd(s)
            if not messagebox.askyesno(
                    "Paket kurulumu",
                    "Bir komut penceresi açılıp şu komut çalıştırılacak:\n\n" + cmd +
                    "\n\nDevam edilsin mi?", parent=win):
                return
            if launch_install(cmd):
                watch()

        def do_copy():
            root.clipboard_clear()
            root.clipboard_append(cmd_var.get())
            status.set("Komut panoya kopyalandı:\n" + cmd_var.get())

        btns = ttk.Frame(win)
        btns.grid(row=4, column=0, sticky="we", padx=10, pady=10)
        install_btn = ttk.Button(btns, text="Seçilenleri kur", command=do_install)
        install_btn.pack(side="left")
        copy_btn = ttk.Button(btns, text="Komutu kopyala", command=do_copy)
        copy_btn.pack(side="left", padx=6)
        ttk.Button(btns, text="Yenile", command=refresh).pack(side="left")
        ttk.Button(btns, text="Kapat", command=win.destroy).pack(side="right")
        ttk.Label(win, foreground="#555555", wraplength=560, justify="left",
                  text="Not: winget Windows 10/11'de hazır gelir; okul bilgisayarında yoksa ya da "
                       "engelliyse pip yöntemlerini kullanın. Kurulum ayrı bir komut penceresinde "
                       "çalışır, bitince durum sütunu kendiliğinden güncellenir.").grid(
            row=5, column=0, sticky="w", padx=10, pady=(0, 10))
        win.bind("<Escape>", lambda _e: win.destroy())
        refresh(first=True)

    fixrow = ttk.Frame(right_f)
    fixrow.grid(row=1, column=0, sticky="we", pady=(4, 0))
    ttk.Button(fixrow, text="Komutu kopyala", command=copy_fix_cmd).grid(row=0, column=0)
    ttk.Button(fixrow, text="CMD aç", command=open_cmd).grid(row=0, column=1, padx=4)
    ttk.Button(fixrow, text="Otomatik kur", command=run_install).grid(row=0, column=2)
    ttk.Button(fixrow, text="Paket listesi...", command=open_pkg_dialog).grid(
        row=1, column=0, columnspan=3, sticky="we", pady=(4, 0))

    bar = ttk.Progressbar(right_f, maximum=100)
    bar.grid(row=2, column=0, sticky="we", pady=4)

    # ------------------------------------------------------------------
    # Müzik çalar (pygame): oynat / duraklat / durdur / ilerleme çubuğu
    # ------------------------------------------------------------------
    pg = None
    player_err = ""
    try:
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        import pygame
        pygame.mixer.init()
        pg = pygame
    except Exception as e:  # pygame yok ya da ses cihazı açılamadı
        player_err = str(e)

    # --- Ağ ayarları: çerez (bot doğrulaması) ve sertifika ---
    opt2 = ttk.Frame(frm)
    opt2.grid(row=5, column=0, columnspan=2, sticky="we")
    ttk.Label(opt2, text="Çerez:").pack(side="left")
    cfg = load_settings()                      # önceki seçimler hatırlanır
    ck_var = tk.StringVar(value=cfg["cookie"] if cfg.get("cookie") in
                          ("Yok", "firefox", "edge", "chrome", "brave") else "firefox")
    client_labels = [c[0] for c in CLIENTS]
    client_var = tk.StringVar(value=cfg["client"] if cfg.get("client") in client_labels
                              else client_labels[0])
    ttk.Combobox(opt2, textvariable=ck_var, width=8, state="readonly",
                 values=["Yok", "firefox", "edge", "chrome", "brave"]).pack(side="left", padx=6)
    nocert_var = tk.BooleanVar(value=False)
    auto_var = tk.BooleanVar(value=bool(cfg.get("auto", True)))
    NET["auto"] = auto_var.get()

    syscerts_var = tk.BooleanVar(value=(os.name == "nt"))
    NET["syscerts"] = syscerts_var.get()

    exported = {"b": ""}      # çerez dosyasının alındığı tarayıcı

    def net_changed(*_):
        b = ck_var.get()
        if b not in ("Yok", exported["b"]) and NET["cookiefile"] == COOKIE_FILE:
            NET["cookiefile"] = ""            # başka tarayıcı seçildi: eski dosyayı bırak
            ck_file_var.set("")
        # dosya zaten bu tarayıcıdan alındıysa tarayıcıyı bir de canlı okumaya gerek yok
        use_file = NET["cookiefile"] == COOKIE_FILE and b == exported["b"]
        NET["browser"] = "" if (b == "Yok" or use_file) else b
        NET["nocert"] = nocert_var.get()
        NET["syscerts"] = syscerts_var.get()
        NET["client"] = dict(CLIENTS).get(client_var.get(), "")
        NET["auto"] = auto_var.get()
        save_settings({"cookie": b, "client": client_var.get(), "auto": auto_var.get()})
        for k in [k for k, v in info_cache.items() if v == "error"]:
            info_cache.pop(k, None)     # hatalı başlıkları yeni ayarla tekrar dene
        info_errors.clear()
        schedule_refresh()

    def pick_cookiefile():
        p = filedialog.askopenfilename(title="cookies.txt seç",
                                       filetypes=[("cookies.txt", "*.txt"), ("Tümü", "*.*")])
        if p:
            NET["cookiefile"] = p
            ck_file_var.set(os.path.basename(p))
            net_changed()

    ck_file_var = tk.StringVar(value="")
    ttk.Button(opt2, text="cookies.txt seç...", command=pick_cookiefile).pack(side="left")
    ttk.Label(opt2, textvariable=ck_file_var).pack(side="left", padx=4)
    ttk.Checkbutton(opt2, text="Sertifikayı atla (okul ağı)", variable=nocert_var,
                    command=net_changed).pack(side="left", padx=10)
    ck_var.trace_add("write", net_changed)
    net_changed()          # açılıştaki seçimi (firefox) ayarlara yansıt

    # --- Çerezleri tarayıcıdan otomatik al + okul ağı sertifikası ---
    opt3 = ttk.Frame(frm)
    opt3.grid(row=6, column=0, columnspan=2, sticky="we", pady=(4, 0))

    def export_done(res):
        export_btn.configure(state="normal")
        if res[0] == "ok":
            NET["cookiefile"] = COOKIE_FILE
            ck_file_var.set(os.path.basename(COOKIE_FILE))
            exported["b"] = res[1]
            if ck_var.get() != res[1]:
                ck_var.set(res[1])
            net_changed()
            status.set("%s tarayıcısından %d çerez alındı ve kaydedildi:\n%s"
                       % (res[1], res[2], COOKIE_FILE))
        else:
            if ck_var.get() in ("firefox", "Yok"):
                tip = ("\nFirefox'ta YouTube'a giriş yapıp bir video açın, Firefox'u kapatın ve "
                       "'Çerezleri tarayıcıdan al' düğmesine basın. Firefox kurulu değilse "
                       "'Paket listesi...'nden kurun.")
            else:
                tip = ("\nChrome/Edge (Windows) çerezleri şifreli tuttuğu için okunamayabilir: "
                       "Firefox kullanın ya da 'cookies.txt seç...' ile eklentiyle alınmış dosyayı gösterin.")
            status.set("ÇEREZ ALINAMADI: " + res[1] + tip)
            add_log("ÇEREZ ALINAMADI: " + res[1])
            if startup["pending"]:     # açılışta alınamadıysa görünür bir uyarı ver
                messagebox.showwarning("Çerez alınamadı", res[1] + "\n" + tip.strip())
        if startup["pending"]:          # açılış beklemesi bitti: pano ve otomatik indirme devam etsin
            startup["pending"] = False
            # çerez alınamadıysa otomatik indirme başlatılmaz; linkler yine de listeye eklenir
            startup["block_auto"] = res[0] != "ok"
            shown = status.get()
            auto_paste()
            startup["block_auto"] = False
            if res[0] != "ok":
                status.set(shown)       # hata mesajı pano mesajıyla ezilmesin
            else:
                maybe_auto_start()

    def do_export():
        if yt_dlp is None:
            messagebox.showerror("Çerezleri al", "Önce yt-dlp kurulmalı ('Paket listesi...').")
            return
        browsers = list(BROWSERS) if ck_var.get() == "Yok" else [ck_var.get()]
        status.set("Çerezler okunuyor: " + ", ".join(browsers) + " ...")
        export_btn.configure(state="disabled")

        def work():
            try:
                b, n = export_cookies(browsers)
                res = ("ok", b, n)
            except Exception as ex:
                res = ("err", str(ex))
            try:
                root.after(0, lambda: export_done(res))
            except Exception:   # pencere kapanmış olabilir
                pass

        threading.Thread(target=work, daemon=True).start()

    def do_delete_cookies():
        try:
            os.remove(COOKIE_FILE)
        except OSError:
            pass
        if NET["cookiefile"] == COOKIE_FILE:
            NET["cookiefile"] = ""
            ck_file_var.set("")
        exported["b"] = ""
        ck_var.set("Yok")              # silinince çerez kullanımı da kapanır
        status.set("Kaydedilen çerez dosyası silindi; çerez kullanılmıyor.")
        net_changed()

    def startup_export():
        """Açılışta seçili tarayıcıdan (varsayılan Firefox) çerezleri otomatik alır."""
        root.after(20000, lambda: startup.update(pending=False))    # güvenlik: takılırsa serbest bırak
        if ck_var.get() == "Yok":
            startup["pending"] = False
            auto_paste()
            return
        if yt_dlp is None:
            startup["pending"] = False
            status.set("ÇEREZ ALINAMADI: yt-dlp kurulu değil. 'Paket listesi...'nden kurun.")
            auto_paste()
            return
        do_export()

    export_btn = ttk.Button(opt3, text="Çerezleri tarayıcıdan al", command=do_export)
    export_btn.pack(side="left")
    ttk.Button(opt3, text="Çerezleri sil", command=do_delete_cookies).pack(side="left", padx=6)
    ttk.Checkbutton(opt3, text="Windows/MEB sertifikasını kullan", variable=syscerts_var,
                    command=net_changed).pack(side="left", padx=6)

    # --- YouTube istemcisi: çerezsiz denemek için ---
    opt4 = ttk.Frame(frm)
    opt4.grid(row=7, column=0, columnspan=2, sticky="we", pady=(4, 0))
    ttk.Label(opt4, text="YouTube istemcisi (çerezsiz deneme):").pack(side="left")
    ttk.Combobox(opt4, textvariable=client_var, values=client_labels, width=30,
                 state="readonly").pack(side="left", padx=6)
    client_var.trace_add("write", net_changed)
    ttk.Checkbutton(opt4, text="Önce çerezsiz dene, olmazsa çerezle yeniden dene",
                    variable=auto_var, command=net_changed).pack(side="left", padx=8)

    # ------------------------------------------------------------------
    # Normal / Gelişmiş mod: normalde yalnızca gerekli düğmeler görünür
    # ------------------------------------------------------------------
    adv_var = tk.BooleanVar(value=bool(cfg.get("advanced", False)))
    adv_widgets = [opt2, opt3, opt4, fixrow, load_btn]

    def apply_mode(resize=True):
        for w in adv_widgets:
            if w is load_btn:
                if adv_var.get():
                    w.pack(side="left", padx=(0, 6), before=paste_btn)
                else:
                    w.pack_forget()
            elif adv_var.get():
                w.grid()
            else:
                w.grid_remove()
        adv_btn.configure(text="Gelişmiş ▲" if adv_var.get() else "Gelişmiş ▼")
        d = load_settings()
        d["advanced"] = adv_var.get()
        save_settings(d)
        if resize:
            root.update_idletasks()
            h = min(frm.winfo_reqheight() + 4, sh - 110)
            root.geometry(f"{root.winfo_width()}x{h}")

    def toggle_mode():
        adv_var.set(not adv_var.get())
        apply_mode()

    adv_btn = ttk.Button(opt, command=toggle_mode, width=12)
    adv_btn.pack(side="right")
    apply_mode(resize=False)

    player = ttk.LabelFrame(frm, text="Müzik çalar", padding=8)
    player.grid(row=8, column=0, columnspan=2, sticky="we", pady=(6, 0))
    player.columnconfigure(1, weight=1)

    tracks = []  # çalma listesindeki dosyaların tam yolları
    P = {"idx": -1, "dur": 0.0, "offset": 0.0, "state": "stopped", "drag": False}
    # state: "stopped" | "playing" | "paused"

    list_frm = ttk.Frame(player)
    list_frm.grid(row=0, column=0, sticky="ns", padx=(0, 10))
    list_frm.rowconfigure(0, weight=1)
    list_box = tk.Listbox(list_frm, height=5, width=26, activestyle="none",
                          exportselection=False)
    list_box.grid(row=0, column=0, sticky="ns")
    list_sb = ttk.Scrollbar(list_frm, orient="vertical", command=list_box.yview)
    list_sb.grid(row=0, column=1, sticky="ns")
    list_box.configure(yscrollcommand=list_sb.set)

    right_p = ttk.Frame(player)
    right_p.grid(row=0, column=1, sticky="nsew")
    right_p.columnconfigure(0, weight=1)

    seek_var = tk.DoubleVar(value=0)
    seek = ttk.Scale(right_p, from_=0, to=100, variable=seek_var)
    seek.grid(row=0, column=0, sticky="we")

    vrow = ttk.Frame(right_p)          # süre (solda) + ses ayarı (sağda)
    vrow.grid(row=1, column=0, sticky="we", pady=(2, 0))
    time_var = tk.StringVar(value="00:00 / 00:00")
    ttk.Label(vrow, textvariable=time_var).pack(side="left")

    ctrl = ttk.Frame(right_p)          # simgeli butonlar
    ctrl.grid(row=2, column=0, sticky="we", pady=(6, 0))

    def fmt(sec):
        sec = int(max(sec, 0))
        return f"{sec // 60:02d}:{sec % 60:02d}"

    def player_ok():
        if pg is None:
            messagebox.showerror(
                "Müzik çalar",
                "Müzik çalar için pygame-ce gerekli:\n\n    pip install pygame-ce\n\n"
                "('Paket listesi...' düğmesiyle de kurabilirsiniz. Python 3.13/3.14'te "
                "'pygame' değil 'pygame-ce' kurun.)\n\n" + player_err)
            return False
        return True

    def track_duration(path):
        try:
            _fd = find_ffmpeg()
            _probe = os.path.join(_fd, "ffprobe") if _fd and shutil.which(
                "ffprobe", path=_fd) else "ffprobe"
            out = subprocess.run(
                [_probe, "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=nw=1:nk=1", path],
                capture_output=True, text=True, timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
            return float(out)
        except Exception:
            try:
                return float(pg.mixer.Sound(path).get_length())
            except Exception:
                return 0.0

    def current_pos():
        if P["state"] == "stopped":
            return 0.0
        played = pg.mixer.music.get_pos()
        return P["offset"] + (played / 1000.0 if played > 0 else 0.0)

    def refresh_ui(pos=None):
        pos = current_pos() if pos is None else pos
        if P["dur"]:
            pos = min(pos, P["dur"])
        seek_var.set(pos)
        time_var.set(f"{fmt(pos)} / {fmt(P['dur'])}")
        play_btn.configure(text="\u23f8" if P["state"] == "playing" else "\u25b6")

    def load_and_play(idx, start=0.0):
        path = tracks[idx]
        if not os.path.exists(path):
            messagebox.showerror("Müzik çalar", "Dosya bulunamadı:\n" + path)
            return
        P["dur"] = track_duration(path)
        seek.configure(to=max(P["dur"], 1))
        try:
            pg.mixer.music.load(path)
            pg.mixer.music.play(start=start)
        except Exception as e:
            messagebox.showerror("Çalma hatası", str(e))
            return
        P.update(idx=idx, offset=start, state="playing")
        list_box.selection_clear(0, "end")
        list_box.selection_set(idx)
        list_box.see(idx)
        refresh_ui(start)

    def toggle_play():
        if not player_ok():
            return
        if P["state"] == "playing":
            pg.mixer.music.pause()
            P["state"] = "paused"
        elif P["state"] == "paused":
            pg.mixer.music.unpause()
            P["state"] = "playing"
        else:
            sel = list_box.curselection()
            idx = sel[0] if sel else (0 if tracks else -1)
            if idx < 0:
                messagebox.showinfo("Müzik çalar", "Listede şarkı yok.")
                return
            load_and_play(idx)
        refresh_ui()

    def stop_play():
        if pg is not None:
            pg.mixer.music.stop()
        P.update(state="stopped", offset=0.0)
        refresh_ui(0)

    def step(delta):
        if not player_ok() or not tracks:
            return
        idx = (P["idx"] + delta) % len(tracks) if P["idx"] >= 0 else 0
        load_and_play(idx)

    def seek_to(sec):
        if P["state"] == "stopped":
            refresh_ui(0)
            return
        was_paused = P["state"] == "paused"
        sec = max(0.0, min(sec, max(P["dur"] - 0.5, 0.0)))
        pg.mixer.music.play(start=sec)
        P["offset"] = sec
        if was_paused:
            pg.mixer.music.pause()
        refresh_ui(sec)

    def x_to_sec(e):
        w = max(seek.winfo_width(), 1)
        return min(max(e.x / w, 0.0), 1.0) * P["dur"]

    def seek_press(e):
        if P["state"] != "stopped" and P["dur"]:
            P["drag"] = True
            v = x_to_sec(e)
            seek_var.set(v)
            time_var.set(f"{fmt(v)} / {fmt(P['dur'])}")
        return "break"

    def seek_motion(e):
        if P["drag"]:
            v = x_to_sec(e)
            seek_var.set(v)
            time_var.set(f"{fmt(v)} / {fmt(P['dur'])}")
        return "break"

    def seek_release(e):
        if P["drag"]:
            P["drag"] = False
            seek_to(x_to_sec(e))
        return "break"

    seek.bind("<ButtonPress-1>", seek_press)
    seek.bind("<B1-Motion>", seek_motion)
    seek.bind("<ButtonRelease-1>", seek_release)

    def add_track(path):
        if path not in tracks:
            tracks.append(path)
            list_box.insert("end", os.path.basename(path))

    def add_files():
        paths = filedialog.askopenfilenames(
            filetypes=[("Ses dosyaları", "*.mp3 *.m4a *.opus *.ogg *.wav *.flac"),
                       ("Tümü", "*.*")])
        for p in paths:
            add_track(p)

    def add_folder():
        folder = dir_var.get().strip()
        if not os.path.isdir(folder):
            messagebox.showinfo("Müzik çalar", "Kayıt klasörü bulunamadı.")
            return
        found = []
        for base, _dirs, files in os.walk(folder):
            for f in files:
                if f.lower().endswith(".mp3"):
                    found.append(os.path.join(base, f))
        for p in sorted(found):
            add_track(p)
        if not found:
            messagebox.showinfo("Müzik çalar", "Klasörde MP3 bulunamadı.")

    def on_double_click(e):
        idx = list_box.nearest(e.y)
        if 0 <= idx < len(tracks) and player_ok():
            load_and_play(idx)

    def set_volume(v):
        if pg is not None:
            pg.mixer.music.set_volume(float(v) / 100.0)

    list_box.bind("<Double-Button-1>", on_double_click)

    def clear_tracks():
        """Çalma listesini (indirilen/eklenen şarkılar) temizler."""
        if pg is not None:
            pg.mixer.music.stop()
        tracks.clear()
        list_box.delete(0, "end")
        P.update(idx=-1, dur=0.0, offset=0.0, state="stopped", drag=False)
        seek.configure(to=100)
        if pg is not None:
            refresh_ui(0)
        else:
            play_btn.configure(text="\u25b6")

    def delete_selected():
        """Listede seçili şarkıyı bilgisayardan kalıcı olarak siler."""
        sel = list_box.curselection()
        if not sel:
            messagebox.showinfo("Şarkıyı sil", "Önce listeden silinecek şarkıyı seçin.")
            return
        i = sel[0]
        path = tracks[i]
        if not messagebox.askyesno(
                "Şarkıyı sil",
                "Bu dosya bilgisayardan kalıcı olarak silinecek:\n\n"
                + os.path.basename(path) + "\n\nEmin misiniz?",
                icon="warning"):
            return
        was_current = (i == P["idx"])
        if was_current and pg is not None:      # çalıyorsa dosya kilidini bırak
            pg.mixer.music.stop()
            try:
                pg.mixer.music.unload()
            except Exception:
                pass
        try:
            if os.path.exists(path):
                os.remove(path)
        except Exception as e:
            messagebox.showerror("Silinemedi", str(e))
            return
        tracks.pop(i)
        list_box.delete(i)
        if was_current:
            P.update(idx=-1, dur=0.0, offset=0.0, state="stopped", drag=False)
            seek.configure(to=100)
            if pg is not None:
                refresh_ui(0)
            else:
                play_btn.configure(text="\u25b6")
        elif P["idx"] > i:
            P["idx"] -= 1
        if tracks:
            list_box.selection_set(min(i, len(tracks) - 1))
        status.set("Şarkı silindi: " + os.path.basename(path))

    # --- Simgeli butonlar + üzerine gelince açıklama (tooltip) ---
    ttk.Style().configure("Icon.TButton", font=("Segoe UI Symbol", 13), padding=2)

    def tip(widget, text):
        tw = {"w": None}

        def show(_e):
            if tw["w"] is not None:
                return
            t = tk.Toplevel(widget)
            t.wm_overrideredirect(True)
            t.wm_geometry(f"+{widget.winfo_rootx()}+{widget.winfo_rooty() + widget.winfo_height() + 4}")
            tk.Label(t, text=text, background="#ffffe0", relief="solid",
                     borderwidth=1, padx=4, pady=1).pack()
            tw["w"] = t

        def hide(_e):
            if tw["w"] is not None:
                tw["w"].destroy()
                tw["w"] = None

        widget.bind("<Enter>", show)
        widget.bind("<Leave>", hide)
        widget.bind("<ButtonPress>", hide, add="+")

    def icon_btn(symbol, tooltip, cmd, **pack):
        b = ttk.Button(ctrl, text=symbol, command=cmd, width=3, style="Icon.TButton")
        b.pack(side="left", **pack)
        tip(b, tooltip)
        return b

    icon_btn("\u23ee", "Önceki", lambda: step(-1))
    play_btn = icon_btn("\u25b6", "Oynat / Duraklat", toggle_play, padx=4)
    icon_btn("\u23f9", "Durdur", stop_play)
    icon_btn("\u23ed", "Sonraki", lambda: step(1), padx=4)
    icon_btn("\U0001F3B5", "Dosya ekle", add_files, padx=(12, 0))
    icon_btn("\U0001F4C1", "Klasörden ekle", add_folder, padx=4)
    icon_btn("\U0001F5D1", "Çalma listesini temizle", clear_tracks)
    icon_btn("\u2716", "Seçili şarkıyı bilgisayardan sil", delete_selected, padx=4)
    vol = ttk.Scale(vrow, from_=0, to=100, length=110, command=set_volume)
    vol.set(80)
    vol.pack(side="right")
    ttk.Label(vrow, text="\U0001F50A").pack(side="right", padx=(8, 4))

    if pg is None:
        time_var.set("Müzik çalar için:  pip install pygame-ce")

    def player_tick():
        try:
            if pg is not None and P["state"] == "playing" and not P["drag"]:
                if not pg.mixer.music.get_busy():  # şarkı bitti
                    if P["idx"] + 1 < len(tracks):
                        load_and_play(P["idx"] + 1)
                    else:
                        stop_play()
                else:
                    refresh_ui()
            elif P["state"] == "paused" and not P["drag"]:
                refresh_ui()
        finally:
            root.after(250, player_tick)

    def on_close():
        try:
            if pg is not None:
                pg.mixer.music.stop()
                pg.mixer.quit()
        except Exception:
            pass
        root.destroy()

    stop_event = threading.Event()

    def ui(fn):
        root.after(0, fn)

    def add_log(msg):
        def _w():
            log_box.configure(state="normal")
            log_box.insert("end", time.strftime("%H:%M:%S ") + msg + "\n")
            log_box.see("end")
            log_box.configure(state="disabled")
        ui(_w)

    def set_progress(pct, text):
        def _w():
            bar.configure(value=pct)
            status.set(text)
        ui(_w)

    def worker(urls, out_dir, q, pl):
        ok = fail = 0
        try:
            ok, fail = run(urls, out_dir, q, pl, set_progress, add_log, stop_event,
                           on_file=lambda p: ui(lambda: add_track(p)),
                           on_url_done=lambda u: ui(lambda: (mark_downloaded(u), remove_link(u))))
        except BaseException as ex:      # ne olursa olsun 'çalışıyor' durumu takılı kalmasın
            import traceback
            add_log("BEKLENMEDİK HATA: " + clean_err(ex))
            add_log(traceback.format_exc()[-700:])
            fail += 1
        def _done():
            status.set(f"Bitti. Başarılı: {ok}  Hatalı: {fail}")
            start_btn.configure(state="normal")
            stop_btn.configure(state="disabled")
            run_state["running"] = False
            update_ready()
            if not stop_event.is_set():
                maybe_auto_start()   # indirme sırasında gelen yeni linkler varsa devam et
        ui(_done)

    def mark_downloaded(url):
        k = link_key(url)
        if k not in downloaded:
            downloaded.add(k)
            save_history(k)

    def maybe_auto_start():
        """Otomatik indirme açıksa, indirilmemiş linkleri indirmeye başlar."""
        if (not auto_dl_var.get() or run_state["running"] or startup["pending"]
                or startup["block_auto"]):
            return
        pend = [l for l in current_links()
                if link_key(l) not in downloaded and link_key(l) not in auto_tried]
        if not pend:
            return
        auto_tried.update(link_key(l) for l in pend)
        start(auto_urls=pend)

    def start(auto_urls=None):
        if startup["pending"]:
            if auto_urls is None:
                status.set("Çerezler okunuyor, birkaç saniye bekleyip tekrar basın.")
            return
        err = check_requirements()
        if err:
            if auto_urls is not None:
                status.set(err)
            else:
                messagebox.showerror("Eksik gereksinim", err)
            return
        if auto_urls is not None:
            urls = list(auto_urls)
        else:
            urls = current_links()
        if not urls:
            if auto_urls is None:
                messagebox.showwarning("Uyarı", "Lütfen en az bir bağlantı girin.")
            return
        stop_event.clear()
        bar.configure(value=0)
        start_btn.configure(state="disabled")
        stop_btn.configure(state="normal")
        run_state["running"] = True
        update_ready()
        threading.Thread(target=worker,
                         args=(urls, dir_var.get().strip(), q_var.get(), pl_var.get()),
                         daemon=True).start()

    def stop():
        stop_event.set()
        status.set("Durduruluyor...")

    def clear_all():
        """Ekrandaki tüm listeleri toplu temizler (diskteki dosyalara dokunmaz)."""
        if run_state["running"]:
            if not messagebox.askyesno("Toplu temizlik",
                                       "İndirme sürüyor. Durdurup tüm listeler temizlensin mi?"):
                return
            stop_event.set()
        urls_box.delete("1.0", "end")          # bağlantılar
        info_cache.clear()                     # başlık/süre listesi
        info_errors.clear()
        render_info()
        clear_log()                            # sonuç / günlük kutusu
        bar.configure(value=0)                 # ilerleme çubuğu
        status.set("Hazır.")
        clear_tracks()                         # müzik çalar listesi (dosyalar silinmez)
        update_ready()

    ttk.Button(mid_f, text="Tümünü\nTemizle", command=clear_all).grid(
        row=2, column=0, sticky="we", pady=(10, 0), ipady=4)

    start_btn.configure(command=start)
    stop_btn.configure(command=stop)

    # Açılışta ve pencereye her dönüldüğünde panoyu kontrol et
    root.bind("<FocusIn>", auto_paste)
    root.after(300, startup_export)      # önce Firefox çerezleri okunur, sonra pano kontrol edilir
    root.after(250, player_tick)

    def clip_poll():
        """Otomatik indirme açıkken pencere arka plandayken de panoyu izler."""
        try:
            if auto_dl_var.get():
                auto_paste()
        finally:
            root.after(1500, clip_poll)

    root.after(1500, clip_poll)
    root.protocol("WM_DELETE_WINDOW", on_close)

    root.update_idletasks()
    win_w = min(max(frm.winfo_reqwidth() + 24, 640), sw - 40)
    win_h = min(frm.winfo_reqheight() + 4, sh - 110)
    root.geometry(f"{win_w}x{win_h}+{max((sw - win_w) // 2, 0)}+{max((sh - win_h) // 2 - 20, 0)}")
    root.mainloop()


# ----------------------------------------------------------------------
def _prepare_environment():
    """Konsolsuz (.exe) çalışmada stdout/stderr None olur; yt-dlp bozulmasın.
    Program klasörü PATH'e eklenir: yanındaki ffmpeg/ffprobe/deno otomatik bulunur."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
    dirs = [os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False)
                                            else __file__))]
    fd = find_ffmpeg()
    if fd:
        dirs.append(fd)
    dirs.extend(extra_bin_dirs())   # winget ve pip (Scripts) ile kurulan deno vb. bulunsun
    os.environ["PATH"] = os.pathsep.join(dirs + [os.environ.get("PATH", "")])


def main():
    _prepare_environment()
    ap = argparse.ArgumentParser(description="YouTube -> MP3 (argümansız çalışırsa arayüz açılır)")
    ap.add_argument("urls", nargs="*", help="video veya playlist bağlantıları")
    ap.add_argument("-f", "--file", help="her satırda bir bağlantı olan .txt dosyası")
    ap.add_argument("-o", "--out", default=default_dir(), help="kayıt klasörü")
    ap.add_argument("-q", "--quality", default="192", choices=["128", "192", "256", "320"])
    ap.add_argument("--playlist", action="store_true",
                    help="watch linkinde list= varsa playlist'in tamamını indir")
    ap.add_argument("--cookies-from-browser", dest="cookies_browser", default="",
                    help="çerezleri tarayıcıdan al (firefox, edge, chrome, brave)")
    ap.add_argument("--cookies", dest="cookies_file", default="", help="cookies.txt dosyası")
    ap.add_argument("--no-check-certificate", action="store_true",
                    help="SSL sertifika doğrulamasını atla")
    ap.add_argument("--no-auto-fallback", action="store_true",
                    help="önce çerezsiz (mweb,tv,web_safari) deneyip çerezle yeniden denemeyi kapat")
    ap.add_argument("--system-certs", action="store_true",
                    help="Windows sertifika deposunu (ve yanındaki MEB .cer dosyasını) kullan")
    args = ap.parse_args()
    NET["syscerts"] = args.system_certs
    NET["browser"] = args.cookies_browser
    NET["cookiefile"] = args.cookies_file
    NET["nocert"] = args.no_check_certificate
    NET["auto"] = not args.no_auto_fallback

    if not args.urls and not args.file:
        gui()
    else:
        sys.exit(cli(args))


if __name__ == "__main__":
    main()
