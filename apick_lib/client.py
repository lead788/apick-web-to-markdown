"""에이픽 REST 호출용 얇은 클라이언트 (표준 라이브러리만 사용, Python 3.9+).
인증: Authorization: Bearer <APICK_API_KEY>. 키는 환경변수로만 받는다."""
import json
import mimetypes
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

DEFAULT_BASE_URL = "https://apick.app"


class ApickError(Exception):
    def __init__(self, message, status=0, code="APICK_ERROR"):
        super().__init__(message)
        self.status = status
        self.code = code


def _redact(text, key):
    out = str(text or "")
    if key:
        out = out.replace(key, "***")
    return re.sub(r"(Bearer\s+)\S+", r"\1***", out, flags=re.I)


def _flatten(name, value, out):
    if value is None:
        return
    if isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            _flatten("%s[%d]" % (name, i), v, out)
    elif isinstance(value, dict):
        for k, v in value.items():
            _flatten("%s[%s]" % (name, k), v, out)
    elif isinstance(value, bool):
        out.append((name, "true" if value else "false"))
    else:
        out.append((name, str(value)))


def _multipart(fields, files):
    boundary = "----apick" + uuid.uuid4().hex
    body = bytearray()
    for name, value in fields:
        body += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, name, value)).encode("utf-8")
    for name, path in files:
        fname = os.path.basename(path)
        ctype = mimetypes.guess_type(fname)[0] or "application/octet-stream"
        with open(path, "rb") as fh:
            data = fh.read()
        body += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\nContent-Type: %s\r\n\r\n" % (boundary, name, fname, ctype)).encode("utf-8")
        body += data + b"\r\n"
    body += ("--%s--\r\n" % boundary).encode("utf-8")
    return bytes(body), "multipart/form-data; boundary=" + boundary


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class ApickClient:
    def __init__(self, api_key=None, base_url=DEFAULT_BASE_URL, timeout=60, transport=None, sleep=time.sleep):
        if not api_key:
            raise ApickError("APICK_API_KEY 환경변수가 필요합니다. (.env.example 참고)", code="APICK_NO_KEY")
        u = urllib.parse.urlparse(base_url)
        if u.scheme != "https" or u.username or u.password:
            raise ApickError("base URL 은 인증 정보 없는 https 주소여야 합니다.", code="APICK_CONFIG")
        self._key = api_key
        self._base = base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport
        self._sleep = sleep
        self._opener = urllib.request.build_opener(_NoRedirect)

    def call(self, endpoint, method="POST", params=None, files=None, json_body=False, output="json", timeout=None):
        """반환: dict(data, cost, bytes?, content_type?, filename?)"""
        params = params or {}
        files = files or {}
        headers = {"Accept": "*/*" if output == "binary" else "application/json", "Authorization": "Bearer " + self._key}
        url = self._base + endpoint
        body = None
        if method == "GET":
            q = urllib.parse.urlencode([(k, str(v)) for k, v in params.items() if v is not None])
            if q:
                url += ("&" if "?" in url else "?") + q
        elif json_body:
            headers["Content-Type"] = "application/json"
            body = json.dumps(params, ensure_ascii=False).encode("utf-8")
        else:
            fields = []
            for k, v in params.items():
                _flatten(k, v, fields)
            body, ctype = _multipart(fields, list(files.items()))
            headers["Content-Type"] = ctype
        for attempt in range(3):
            try:
                status, rheaders, raw = self._send(method, url, headers, body, timeout or self._timeout)
            except ApickError:
                raise
            except Exception as e:  # 네트워크 오류는 재시도하지 않는다(과금 요청 중복 방지).
                raise ApickError(_redact(str(e) or "네트워크 오류", self._key), code="APICK_NETWORK")
            # 처리되지 않았음이 확실한 429·503 만 재시도한다.
            if status in (429, 503) and attempt < 2:
                try:
                    wait = min(float(rheaders.get("retry-after") or 2 * (attempt + 1)), 20)
                except ValueError:
                    wait = 2 * (attempt + 1)
                self._sleep(wait)
                continue
            return self._read(status, rheaders, raw, output)

    def _send(self, method, url, headers, body, timeout):
        if self._transport:
            return self._transport(method, url, headers, body, timeout)
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with self._opener.open(req, timeout=timeout) as res:
                return res.status, {k.lower(): v for k, v in res.headers.items()}, res.read()
        except urllib.error.HTTPError as e:
            return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()
        except TimeoutError:
            raise ApickError("요청 시간이 초과되었습니다.", code="APICK_TIMEOUT")
        except urllib.error.URLError as e:
            if isinstance(getattr(e, "reason", None), TimeoutError):
                raise ApickError("요청 시간이 초과되었습니다.", code="APICK_TIMEOUT")
            raise

    def _read(self, status, headers, raw, output):
        ctype = (headers.get("content-type") or "").lower()
        ok = 200 <= status < 300
        if output == "binary" and ok and "json" not in ctype:
            cd = headers.get("content-disposition") or ""
            m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd, re.I)
            return {"data": None, "cost": None, "bytes": raw, "content_type": ctype.split(";")[0],
                    "filename": urllib.parse.unquote(m.group(1)) if m else None}
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except Exception:
            body = None
        # 자막처럼 본문 자체가 텍스트인 정상 응답은 {text} 로 감싼다.
        if body is None and ok and raw and raw.strip() and "json" not in ctype:
            return {"data": {"text": raw.decode("utf-8", "replace")}, "cost": None}
        if body is None:
            raise ApickError("예상하지 못한 응답입니다 (HTTP %d)." % status, status=status, code="APICK_INVALID_RESPONSE")
        d = body.get("data") if isinstance(body, dict) else None
        r = body.get("result") if isinstance(body, dict) else None
        cands = [d.get("error") if isinstance(d, dict) else None, r.get("error") if isinstance(r, dict) else None,
                 body.get("error") if isinstance(body, dict) else None, body.get("message") if isinstance(body, dict) else None,
                 body.get("msg") if isinstance(body, dict) else None]
        msg = next((c for c in cands if isinstance(c, str) and c.strip()), None)
        api = body.get("api") if isinstance(body, dict) else None
        failed = (not ok) or (isinstance(api, dict) and api.get("success") is False) or \
            (isinstance(d, dict) and d.get("error")) or (isinstance(r, dict) and r.get("error"))
        if failed:
            raise ApickError(_redact(msg or "요청이 실패했습니다 (HTTP %d)." % status, self._key), status=status,
                             code="APICK_AUTH" if status == 401 else "APICK_API")
        data = body["data"] if isinstance(body, dict) and "data" in body else body
        cost = api.get("cost") if isinstance(api, dict) else None
        return {"data": data, "cost": cost}
