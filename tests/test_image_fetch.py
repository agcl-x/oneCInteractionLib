import io

import pytest

from oneCInteraction import ValidationError, image_fetch

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


class Resp:
    def __init__(self, status=200, body=PNG, headers=None):
        self.status, self._body, self._h = status, io.BytesIO(body), {"Content-Type": "image/png", **(headers or {})}

    def getheader(self, k, d=None):
        return self._h.get(k, d)

    def read(self, n=-1):
        return self._body.read(n)


class Conn:
    def close(self):
        pass


@pytest.fixture
def net(monkeypatch):
    """resolve() -> public ip unless the host says otherwise; _open() serves the queued responses and records (host, ip)."""
    st = {"ips": {}, "queue": [], "calls": []}
    monkeypatch.setattr(image_fetch, "_resolve", lambda h, p: st["ips"].get(h, ["93.184.216.34"]))

    def fake_open(parts, ip, timeout):
        st["calls"].append((parts.hostname, ip, parts.path))
        return Conn(), st["queue"].pop(0)
    monkeypatch.setattr(image_fetch, "_open", fake_open)
    return st


HOSTS = ("shop.example.com",)


def test_downloads_allowed_image_and_reports_type_hash_name(net):
    net["queue"].append(Resp())
    r = image_fetch.fetch_image("https://shop.example.com/img/My%20photo.png?x=1", HOSTS)
    assert r.content_type == "image/png" and r.extension == ".png" and r.data == PNG and len(r.sha256) == 64 and r.file_name == "My photo.png"
    assert net["calls"] == [("shop.example.com", "93.184.216.34", "/img/My%20photo.png")]     # connected to the checked address


def test_subdomain_of_allowed_host_ok_lookalike_refused(net):
    net["queue"].append(Resp())
    image_fetch.fetch_image("https://cdn.shop.example.com/a.png", HOSTS)
    for bad in ("https://evilshop.example.com/a.png", "https://shop.example.com.evil.io/a.png", "https://example.com/a.png"):
        with pytest.raises(ValidationError, match="не входить"):
            image_fetch.fetch_image(bad, HOSTS)


def test_empty_allow_list_refuses_everything(net):
    with pytest.raises(ValidationError, match="порожній"):
        image_fetch.fetch_image("https://shop.example.com/a.png", ())
    assert net["calls"] == []


@pytest.mark.parametrize("url,msg", [("http://shop.example.com/a.png", "https"), ("ftp://shop.example.com/a.png", "https"), ("", "Порожнє"),
                                     ("https://u:p@shop.example.com/a.png", "логіном"), ("https://shop.example.com:8443/a.png", "порти")])
def test_bad_urls(net, url, msg):
    with pytest.raises(ValidationError, match=msg):
        image_fetch.fetch_image(url, HOSTS)


def test_http_only_when_enabled(net):
    net["queue"].append(Resp())
    assert image_fetch.fetch_image("http://shop.example.com/a.png", HOSTS, b_allowHttpIn=True).extension == ".png"


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1", "::ffff:127.0.0.1"])
def test_private_addresses_refused_even_for_allowed_host(net, ip):
    net["ips"]["shop.example.com"] = ["93.184.216.34", ip]          # one bad address is enough
    with pytest.raises(ValidationError, match="непублічну"):
        image_fetch.fetch_image("https://shop.example.com/a.png", HOSTS)
    assert net["calls"] == []


def test_ip_literal_host_must_be_listed_and_public(net):
    with pytest.raises(ValidationError):
        image_fetch.fetch_image("https://127.0.0.1/a.png", ("127.0.0.1",))


def test_redirect_is_followed_but_rechecked(net):
    net["queue"] += [Resp(302, b"", {"Location": "/real.png"}), Resp()]
    assert image_fetch.fetch_image("https://shop.example.com/a", HOSTS).url == "https://shop.example.com/real.png"
    net["queue"] += [Resp(302, b"", {"Location": "https://evil.io/x.png"})]
    with pytest.raises(ValidationError, match="evil.io"):
        image_fetch.fetch_image("https://shop.example.com/a", HOSTS)
    net["ips"]["cdn.shop.example.com"] = ["10.1.1.1"]
    net["queue"] += [Resp(301, b"", {"Location": "https://cdn.shop.example.com/x.png"})]
    with pytest.raises(ValidationError, match="непублічну"):
        image_fetch.fetch_image("https://shop.example.com/a", HOSTS)


def test_redirect_loop_is_cut(net):
    net["queue"] += [Resp(302, b"", {"Location": "/a"}) for _ in range(5)]
    with pytest.raises(ValidationError, match="переспрямувань"):
        image_fetch.fetch_image("https://shop.example.com/a", HOSTS)


def test_size_limit_by_header_and_by_body(net):
    net["queue"].append(Resp(headers={"Content-Length": "5000"}))
    with pytest.raises(ValidationError, match="завеликий"):
        image_fetch.fetch_image("https://shop.example.com/a.png", HOSTS, n_maxBytesIn=1000)
    net["queue"].append(Resp(body=PNG + b"\x00" * 2000))              # no Content-Length: counted while reading
    with pytest.raises(ValidationError, match="завеликий"):
        image_fetch.fetch_image("https://shop.example.com/a.png", HOSTS, n_maxBytesIn=1000)


def test_content_type_and_magic_bytes(net):
    net["queue"].append(Resp(headers={"Content-Type": "text/html"}))
    with pytest.raises(ValidationError, match="Content-Type"):
        image_fetch.fetch_image("https://shop.example.com/a.png", HOSTS)
    net["queue"].append(Resp(body=b"<html>not an image</html>"))        # image header, html body
    with pytest.raises(ValidationError, match="не схожий"):
        image_fetch.fetch_image("https://shop.example.com/a.png", HOSTS)
    net["queue"].append(Resp(body=JPG, headers={"Content-Type": "application/octet-stream"}))
    assert image_fetch.fetch_image("https://shop.example.com/a", HOSTS).content_type == "image/jpeg"     # the bytes decide
    net["queue"].append(Resp(body=b"<svg/>", headers={"Content-Type": "image/svg+xml"}))
    with pytest.raises(ValidationError, match="Content-Type"):
        image_fetch.fetch_image("https://shop.example.com/a.svg", HOSTS)


def test_http_errors(net):
    net["queue"].append(Resp(404, b""))
    with pytest.raises(ValidationError, match="404"):
        image_fetch.fetch_image("https://shop.example.com/a.png", HOSTS)


def test_normalize_hosts():
    assert image_fetch.normalize_hosts("A.com, *.b.com ;.c.com.") == ("a.com", "b.com", "c.com")
    assert image_fetch.normalize_hosts(None) == ()


def test_star_allows_any_public_host_but_keeps_other_limits(net):
    assert image_fetch.normalize_hosts("a.com, *") == ("*",)
    net["queue"].append(Resp())
    assert image_fetch.fetch_image("https://anything.example.org/a.png", ("*",)).extension == ".png"
    net["ips"]["intranet.example.org"] = ["10.0.0.7"]
    with pytest.raises(ValidationError, match="непублічну"):
        image_fetch.fetch_image("https://intranet.example.org/a.png", "*")
    with pytest.raises(ValidationError, match="https"):
        image_fetch.fetch_image("http://anything.example.org/a.png", "*")
    net["queue"].append(Resp(body=b"<html></html>"))
    with pytest.raises(ValidationError, match="не схожий"):
        image_fetch.fetch_image("https://anything.example.org/a.png", "*")


def _pil(fmt, mode="RGB", **kw):
    from PIL import Image
    b = io.BytesIO()
    Image.new(mode, (8, 8), (200, 10, 10, 0) if mode == "RGBA" else (200, 10, 10)).save(b, fmt, **kw)
    return b.getvalue()


def test_bmp_is_kept_as_is(net):
    from PIL import Image  # noqa: F401
    bmp = _pil("BMP")
    net["queue"].append(Resp(body=bmp, headers={"Content-Type": "image/bmp"}))
    r = image_fetch.fetch_image("https://shop.example.com/a.bmp", HOSTS)
    assert r.content_type == "image/bmp" and r.extension == ".bmp" and r.data == bmp and r.converted_from == ""


def test_webp_without_transparency_becomes_jpeg(net):
    net["queue"].append(Resp(body=_pil("WEBP"), headers={"Content-Type": "image/webp"}))
    r = image_fetch.fetch_image("https://shop.example.com/a.webp", HOSTS)
    assert (r.content_type, r.extension, r.converted_from) == ("image/jpeg", ".jpg", "image/webp") and r.data[:3] == b"\xff\xd8\xff"
    assert image_fetch.sniff_type(r.data) == "image/jpeg" and len(r.sha256) == 64


def test_webp_with_transparency_and_gif_become_png_or_jpeg(net):
    net["queue"].append(Resp(body=_pil("WEBP", "RGBA", lossless=True), headers={"Content-Type": "image/webp"}))
    assert image_fetch.fetch_image("https://shop.example.com/a.webp", HOSTS).content_type == "image/png"
    net["queue"].append(Resp(body=_pil("GIF", "P"), headers={"Content-Type": "image/gif"}))
    r = image_fetch.fetch_image("https://shop.example.com/a.gif", HOSTS)
    assert r.converted_from == "image/gif" and r.extension in (".jpg", ".png")


def test_broken_webp_and_missing_pillow_are_refused(net, monkeypatch):
    net["queue"].append(Resp(body=b"RIFF\x00\x00\x00\x00WEBPgarbage", headers={"Content-Type": "image/webp"}))
    with pytest.raises(ValidationError, match="конвертувати"):
        image_fetch.fetch_image("https://shop.example.com/a.webp", HOSTS)
    import sys
    monkeypatch.setitem(sys.modules, "PIL", None)
    net["queue"].append(Resp(body=b"RIFF\x00\x00\x00\x00WEBPxxxx", headers={"Content-Type": "image/webp"}))
    with pytest.raises(ValidationError, match="Pillow"):
        image_fetch.fetch_image("https://shop.example.com/a.webp", HOSTS)


def test_tiff_and_ico_are_refused(net):
    for body in (b"II*\x00" + b"\x00" * 40, b"\x00\x00\x01\x00" + b"\x00" * 40):
        net["queue"].append(Resp(body=body, headers={"Content-Type": "image/tiff"}))
        with pytest.raises(ValidationError):
            image_fetch.fetch_image("https://shop.example.com/a.tif", HOSTS)
