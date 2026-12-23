"""Safe server-side download of a product image by URL (used by `catalog.attach_product_image`).

The server fetches whatever URL it is given, so the rules are strict:
  * only hosts from an explicit allow-list (exact host or a subdomain of an entry); an empty list refuses everything;
    the entry '*' allows any host (all the other rules below still apply);
  * https only (http must be switched on explicitly), no credentials in the URL, only the default port;
  * every address the host resolves to must be public (no loopback, private, link-local, reserved), and the connection
    goes to the address that was checked (no second DNS lookup, so no DNS rebinding);
  * redirects are followed by hand (at most MAX_REDIRECTS) and every hop passes the same checks;
  * the body is read with a hard size cap, the declared Content-Type must be an image (or a generic binary one) and the
    bytes themselves must look like jpeg / png / webp / gif / bmp (the content, not the header, decides the type).
Only formats the 1C client can show are stored: jpeg, png, bmp. A webp or gif (first frame) is converted to png (when it has
transparency) or jpeg with Pillow; without Pillow such a file is refused. tiff, ico and everything else are refused."""
import hashlib
import http.client
import ipaddress
import socket
import ssl
from dataclasses import dataclass
from urllib.parse import unquote, urljoin, urlsplit

from .errors import ValidationError

MAX_REDIRECTS = 3
DEFAULT_MAX_BYTES = 15 * 1024 * 1024
DEFAULT_TIMEOUT = 15
EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "image/bmp": ".bmp"}   # what a server may send
STORE_EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/bmp": ".bmp"}                                      # what 1C accepts
MAX_PIXELS = 50_000_000
_GENERIC_TYPES = ("", "application/octet-stream", "binary/octet-stream", "application/x-octet-stream")


@dataclass
class FetchedImage:
    data: bytes
    content_type: str
    extension: str
    sha256: str
    url: str            # final URL after redirects
    file_name: str      # name taken from the URL path ('' when the path has none)
    converted_from: str = ""    # original type when the file was converted (webp/gif -> jpeg/png)


def sniff_type(b_dataIn: bytes) -> str:
    """Image type by the first bytes, '' when it is not one of the supported formats."""
    if b_dataIn[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if b_dataIn[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if b_dataIn[:4] == b"RIFF" and b_dataIn[8:12] == b"WEBP":
        return "image/webp"
    if b_dataIn[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if b_dataIn[:2] == b"BM" and len(b_dataIn) > 26:
        return "image/bmp"
    return ""


def convert_for_1c(b_dataIn: bytes, s_typeIn: str):
    """webp/gif (first frame) -> (bytes, 'image/png') when there is transparency, else (bytes, 'image/jpeg'). Needs Pillow."""
    try:
        from PIL import Image
    except ImportError as e:
        raise ValidationError(f"Формат {s_typeIn} 1С не відкриває, а для автоконвертації потрібна бібліотека Pillow (pip install Pillow). "
                              f"Дозволено лише jpg, png, bmp.") from e
    import io
    try:
        Image.MAX_IMAGE_PIXELS = MAX_PIXELS
        with Image.open(io.BytesIO(b_dataIn)) as c_img:
            c_img.seek(0)
            b_alpha = c_img.mode in ("RGBA", "LA", "PA") or (c_img.mode == "P" and "transparency" in c_img.info)
            c_out, c_buf = c_img.convert("RGBA" if b_alpha else "RGB"), io.BytesIO()
            c_out.save(c_buf, "PNG" if b_alpha else "JPEG", **({} if b_alpha else {"quality": 92}))
    except Exception as e:  # noqa: BLE001  Pillow raises many kinds of errors on broken files
        raise ValidationError(f"Не вдалося конвертувати {s_typeIn} у jpg/png: {e}") from e
    return c_buf.getvalue(), ("image/png" if b_alpha else "image/jpeg")


def normalize_hosts(c_hostsIn) -> tuple:
    """'a.com, *.b.com' or a list -> ('a.com', 'b.com') lower-case, without wildcards (an entry also covers its subdomains)."""
    l_raw = c_hostsIn.replace(";", ",").split(",") if isinstance(c_hostsIn, str) else list(c_hostsIn or [])
    if any(str(x).strip() == "*" for x in l_raw):
        return ("*",)
    return tuple(h for h in (str(x).strip().lower().lstrip("*").lstrip(".").rstrip(".") for x in l_raw) if h)


def host_allowed(s_hostIn: str, c_allowedIn) -> bool:
    s_host = (s_hostIn or "").lower().rstrip(".")
    l_allowed = normalize_hosts(c_allowedIn)
    return bool(s_host) and ("*" in l_allowed or any(s_host == h or s_host.endswith("." + h) for h in l_allowed))


def _resolve(s_hostIn: str, n_portIn: int) -> list:
    try:
        return sorted({ai[4][0] for ai in socket.getaddrinfo(s_hostIn, n_portIn, type=socket.SOCK_STREAM)})
    except OSError as e:
        raise ValidationError(f"Не вдалося визначити адресу хоста '{s_hostIn}': {e}") from e


def _is_public(s_ipIn: str) -> bool:
    c_ip = ipaddress.ip_address(s_ipIn.split("%")[0])
    if getattr(c_ip, "ipv4_mapped", None):
        c_ip = c_ip.ipv4_mapped
    return c_ip.is_global and not c_ip.is_multicast


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connects to an address that was already checked, but still verifies the certificate for the host name."""

    def __init__(self, s_hostIn, s_ipIn, **kw):
        super().__init__(s_hostIn, **kw)
        self._ip = s_ipIn

    def connect(self):
        c_sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(c_sock, server_hostname=self.host)


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, s_hostIn, s_ipIn, **kw):
        super().__init__(s_hostIn, **kw)
        self._ip = s_ipIn

    def connect(self):
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


def _open(c_partsIn, s_ipIn: str, n_timeoutIn: float):
    """GET request to the pinned address. Returns (connection, response); the caller closes the connection. Tests replace this."""
    s_path = (c_partsIn.path or "/") + (f"?{c_partsIn.query}" if c_partsIn.query else "")
    if c_partsIn.scheme == "https":
        c_conn = _PinnedHTTPSConnection(c_partsIn.hostname, s_ipIn, timeout=n_timeoutIn, context=ssl.create_default_context())
    else:
        c_conn = _PinnedHTTPConnection(c_partsIn.hostname, s_ipIn, timeout=n_timeoutIn)
    c_conn.request("GET", s_path, headers={"Accept": "image/*", "User-Agent": "oneCInteraction-image-fetch", "Accept-Encoding": "identity"})
    return c_conn, c_conn.getresponse()


def check_url(s_urlIn: str, c_allowedHostsIn, b_allowHttpIn: bool = False):
    """Validates a URL against the rules above (without downloading). Returns (parts, [checked ip addresses])."""
    s_url = (s_urlIn or "").strip()
    if not s_url:
        raise ValidationError("Порожнє посилання на зображення.")
    if not normalize_hosts(c_allowedHostsIn):
        raise ValidationError("Список дозволених сайтів для фото порожній (ONEC_IMAGE_ALLOWED_HOSTS): завантаження вимкнене.")
    try:
        c_parts = urlsplit(s_url)
        n_port = c_parts.port
    except ValueError as e:
        raise ValidationError(f"Некоректне посилання: {e}") from e
    if c_parts.scheme not in ("https", "http") or not c_parts.hostname:
        raise ValidationError("Потрібне повне посилання https://…")
    if c_parts.scheme == "http" and not b_allowHttpIn:
        raise ValidationError("Дозволено лише https (http вимкнено).")
    if c_parts.username or c_parts.password:
        raise ValidationError("Посилання з логіном і паролем не підтримуються.")
    if n_port not in (None, 443 if c_parts.scheme == "https" else 80):
        raise ValidationError("Нестандартні порти не дозволені.")
    if not host_allowed(c_parts.hostname, c_allowedHostsIn):
        raise ValidationError(f"Сайт '{c_parts.hostname}' не входить до дозволених ({', '.join(normalize_hosts(c_allowedHostsIn))}).")
    try:
        ipaddress.ip_address(c_parts.hostname)
        l_ips = [c_parts.hostname]
    except ValueError:
        l_ips = _resolve(c_parts.hostname, n_port or (443 if c_parts.scheme == "https" else 80))
    if not l_ips or not all(_is_public(ip) for ip in l_ips):
        raise ValidationError(f"Хост '{c_parts.hostname}' вказує на непублічну адресу ({', '.join(l_ips)}): відхилено.")
    return c_parts, l_ips


def fetch_image(s_urlIn: str, c_allowedHostsIn, n_maxBytesIn: int = DEFAULT_MAX_BYTES, n_timeoutIn: float = DEFAULT_TIMEOUT,
                b_allowHttpIn: bool = False) -> FetchedImage:
    """Downloads one image under the rules in the module docstring. Raises ValidationError (Ukrainian text) on any violation."""
    s_url = (s_urlIn or "").strip()
    for _ in range(MAX_REDIRECTS + 1):
        c_parts, l_ips = check_url(s_url, c_allowedHostsIn, b_allowHttpIn)
        c_conn, c_resp = None, None
        try:
            try:
                c_conn, c_resp = _open(c_parts, l_ips[0], n_timeoutIn)
            except (OSError, http.client.HTTPException) as e:
                raise ValidationError(f"Не вдалося завантажити {c_parts.hostname}: {e}") from e
            n_status = c_resp.status
            if n_status in (301, 302, 303, 307, 308):
                s_loc = c_resp.getheader("Location")
                if not s_loc:
                    raise ValidationError(f"Переспрямування без адреси (HTTP {n_status}).")
                s_url = urljoin(s_url, s_loc)
                continue
            if n_status != 200:
                raise ValidationError(f"Сайт відповів HTTP {n_status}.")
            s_type = (c_resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
            if s_type not in EXTENSIONS and s_type not in _GENERIC_TYPES:
                raise ValidationError(f"Це не зображення: Content-Type '{s_type}'.")
            try:
                n_declared = int(c_resp.getheader("Content-Length") or 0)
            except ValueError:
                n_declared = 0
            if n_declared > n_maxBytesIn:
                raise ValidationError(f"Файл завеликий: {n_declared} байт (максимум {n_maxBytesIn}).")
            try:
                b_data = c_resp.read(n_maxBytesIn + 1)
            except (OSError, http.client.HTTPException) as e:
                raise ValidationError(f"Обірване завантаження: {e}") from e
        finally:
            if c_conn is not None:
                c_conn.close()
        if len(b_data) > n_maxBytesIn:
            raise ValidationError(f"Файл завеликий (понад {n_maxBytesIn} байт).")
        s_real = sniff_type(b_data)
        if not s_real:
            raise ValidationError("Вміст не схожий на зображення (підтримуються jpg, png, webp, gif, bmp).")
        s_from = ""
        if s_real not in STORE_EXTENSIONS:
            s_from = s_real
            b_data, s_real = convert_for_1c(b_data, s_from)
            if len(b_data) > n_maxBytesIn:
                raise ValidationError(f"Після конвертації файл завеликий (понад {n_maxBytesIn} байт).")
        s_name = unquote((c_parts.path or "").rsplit("/", 1)[-1])
        return FetchedImage(b_data, s_real, STORE_EXTENSIONS[s_real], hashlib.sha256(b_data).hexdigest(), s_url, s_name, s_from)
    raise ValidationError(f"Забагато переспрямувань (більше {MAX_REDIRECTS}).")
