"""선언형 레시피(recipe.json)를 실행하는 공통 엔진. 입력 읽기 → 검증 → 호출 → 정리 → 출력."""
import argparse
import hashlib
import json
import os
import re
import sys
import time

from .client import ApickClient, ApickError

COST_GUARD = 10  # 호출 수가 이보다 많으면 --yes 가 있어야 실행한다.


# ───────── 값 정규화 ─────────
def _digits(v):
    return re.sub(r"\D", "", v)


def _bizno10(v):
    d = _digits(v)
    if len(d) != 10:
        raise ValueError("사업자등록번호는 숫자 10자리여야 합니다")
    return d


def _crno13(v):
    d = _digits(v)
    if len(d) != 13:
        raise ValueError("법인등록번호는 숫자 13자리여야 합니다")
    return d


def _email(v):
    s = v.strip().lower()
    if not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", s):
        raise ValueError("이메일 형식이 아닙니다")
    return s


def _phone(v):
    d = re.sub(r"[^\d+]", "", v)
    if len(_digits(d)) < 8:
        raise ValueError("전화번호 형식이 아닙니다")
    return d


def _carno(v):
    s = re.sub(r"\s+", "", v)
    if not re.match(r"^\d{2,3}[가-힣]\d{4}$", s):
        raise ValueError("차량번호 형식이 아닙니다 (예: 12가3456)")
    return s


def _tracking(v):
    s = re.sub(r"[\s-]", "", v)
    if not re.match(r"^[0-9A-Za-z]{8,30}$", s):
        raise ValueError("운송장번호 형식이 아닙니다")
    return s


def _url(v):
    from urllib.parse import urlparse
    s = v.strip() if re.match(r"^https?://", v.strip(), re.I) else "https://" + v.strip()
    try:
        u = urlparse(s)
    except Exception:
        raise ValueError("URL 형식이 아닙니다")
    if u.scheme not in ("http", "https") or not u.hostname or "." not in u.hostname:
        raise ValueError("URL 형식이 아닙니다")
    return u.geturl() if u.path else u.geturl() + "/"


def _domain(v):
    s = re.sub(r"/.*$", "", re.sub(r"^https?://", "", v.strip().lower()))
    if not re.match(r"^[a-z0-9.-]+\.[a-z]{2,}$", s):
        raise ValueError("도메인 형식이 아닙니다")
    return s


def _ip(v):
    s = v.strip()
    if not (re.match(r"^(\d{1,3}\.){3}\d{1,3}$", s) or re.match(r"^[0-9a-fA-F:]+$", s)):
        raise ValueError("IP 주소 형식이 아닙니다")
    return s


def _yyyymm(v):
    d = _digits(v)
    if not re.match(r"^(19|20)\d{2}(0[1-9]|1[0-2])$", d):
        raise ValueError("YYYYMM 형식이어야 합니다")
    return d


def _lawd5(v):
    d = _digits(v)
    if len(d) != 5:
        raise ValueError("법정동코드 앞 5자리여야 합니다")
    return d


def _keyword(v):
    s = v.strip()
    if not s:
        raise ValueError("검색어가 비어 있습니다")
    if len(s) > 200:
        raise ValueError("검색어는 200자 이내여야 합니다")
    return s


def _text(v):
    if not v.strip():
        raise ValueError("내용이 비어 있습니다")
    return v


def _appid(v):
    d = _digits(v)
    if not d:
        raise ValueError("숫자 앱 ID 가 필요합니다")
    return d


def _ym7(v):
    m = re.match(r"^(\d{4})[-./]?(\d{2})$", v.strip())
    if not m:
        raise ValueError("YYYY-MM 형식이어야 합니다")
    return "%s-%s" % (m.group(1), m.group(2))


def _date(v):
    m = re.match(r"^(\d{4})[-./]?(\d{2})[-./]?(\d{2})$", v.strip())
    if not m:
        raise ValueError("YYYY-MM-DD 형식이어야 합니다")
    return "%s-%s-%s" % m.groups()


def _coords(v):
    s = v.strip()
    if not re.match(r"^-?\d+(\.\d+)?\s*[, ]\s*-?\d+(\.\d+)?", s):
        raise ValueError("경도,위도 형식이어야 합니다")
    return s


NORMALIZERS = {
    "none": lambda v: v, "trim": lambda v: v.strip(), "digits": _digits, "bizno10": _bizno10, "crno13": _crno13,
    "email": _email, "phone": _phone, "carno": _carno, "tracking": _tracking, "url": _url, "domain": _domain, "ip": _ip,
    "yyyymm": _yyyymm, "lawd5": _lawd5, "keyword": _keyword, "text": _text, "asin": lambda v: v.strip(), "appid": _appid,
    "symbols": lambda v: v.strip().upper(), "ym7": _ym7, "date": _date, "coords": _coords,
}


# ───────── 응답 탐색 ─────────
def deep_pick(data, keys, max_depth=5):
    if data is None:
        return None
    keys = keys if isinstance(keys, list) else [keys]
    if isinstance(data, dict):
        for k in keys:
            if k in data:
                return data[k]
    level = [data]
    for _ in range(max_depth):
        nxt = []
        for node in level:
            if isinstance(node, list):
                kids = node[:3]
            elif isinstance(node, dict):
                kids = list(node.values())
            else:
                kids = []
            for kid in kids:
                if isinstance(kid, (dict, list)):
                    if isinstance(kid, dict):
                        for k in keys:
                            if k in kid:
                                return kid[k]
                    nxt.append(kid)
        level = nxt
        if not level:
            break
    return None


def pick_chain(data, path):
    plain = [p for p in path if "." not in p]
    dotted = [p for p in path if "." in p]
    for d in dotted:
        cur = data
        for seg in d.split("."):
            if isinstance(cur, list) and seg.isdigit():
                cur = cur[int(seg)] if int(seg) < len(cur) else None
            elif isinstance(cur, dict):
                cur = cur.get(seg)
            else:
                cur = None
                break
        if cur is not None and cur != "":
            return cur
    return deep_pick(data, plain) if plain else None


# ───────── 서식 ─────────
def _norm_num(n):
    if isinstance(n, float) and n.is_integer():
        return int(n)
    return n


def _loc(n):
    n = _norm_num(n)
    if isinstance(n, int):
        return "{:,}".format(n)
    return "{:,.3f}".format(n).rstrip("0").rstrip(".")


def _to_num(v, strip):
    if v is None or v == "":
        return None
    try:
        n = float(re.sub(strip, "", str(v)))
        if n != n or n in (float("inf"), float("-inf")):
            return None
        return n
    except (ValueError, TypeError):
        return None


def _compact(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def _round2(n):
    return _norm_num(round(n * 100) / 100)


def fmt_value(v, fmt=None):
    if v is None:
        return ""
    f = str(fmt or "str")
    name, sep, arg = f.partition(":")
    arg = arg if sep else None
    if name == "num":
        n = _to_num(v, r",")
        return _norm_num(n) if n is not None else ""
    if name == "won":
        n = _to_num(v, r"[,원\s]")
        return _loc(n) if n is not None else str(v)
    if name == "pct":
        n = _to_num(v, r"[%\s]")
        return "%s%%" % _round2(n) if n is not None else str(v)
    if name == "date":
        s = str(v).strip()
        m = re.match(r"^(\d{4})[-./]?(\d{2})[-./]?(\d{2})", s)
        return "%s-%s-%s" % m.groups() if m else s
    if name == "count":
        if isinstance(v, (list, dict)):
            return len(v)
        return 0 if v == "" else 1
    if name == "first":
        return fmt_value(v[0] if v else None, "str") if isinstance(v, list) else fmt_value(v, "str")
    if name == "join":
        return (arg if arg is not None else " | ").join(str(fmt_value(x, "str")) for x in v) if isinstance(v, list) else fmt_value(v, "str")
    if name == "cut":
        s = str(fmt_value(v, "str"))
        n = int(arg) if arg and arg.isdigit() and int(arg) else 80
        return s[:n] + "…" if len(s) > n else s
    if name == "re":
        m = re.search(arg or "", str(v), re.I)
        return ((m.group(1) if m.lastindex and m.group(1) is not None else m.group(0)).strip()) if m else ""
    if name == "sha8":
        return hashlib.sha256((v if isinstance(v, str) else _compact(v)).encode("utf-8")).hexdigest()[:8]
    if name == "len":
        return len(str(v))
    if name == "lower":
        return str(v).lower()
    if name == "yn":
        return "Y" if (v is True or re.match(r"^(y|yes|true|1)$", str(v), re.I)) else "N"
    if isinstance(v, str):
        return re.sub(r"\s+", " ", v).strip()
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return _norm_num(v)
    if isinstance(v, list):
        if all(x is None or not isinstance(x, (dict, list)) for x in v):
            return " | ".join("" if x is None else str(_norm_num(x)) for x in v)
        return _compact(v)
    return _compact(v)


# ───────── 템플릿 ─────────
def resolve_tpl(tpl, ctx):
    if tpl is None:
        return None
    if isinstance(tpl, list):
        out = [resolve_tpl(t, ctx) for t in tpl]
        return [t for t in out if t is not None]
    if isinstance(tpl, dict):
        out = {}
        for k, v in tpl.items():
            r = resolve_tpl(v, ctx)
            if r is not None:
                out[k] = r
        return out
    if not isinstance(tpl, str):
        return tpl

    def one(ref):
        if ref == "input":
            return ctx["input"]
        if ref == "input.year":
            return str(ctx["input"])[:4]
        if ref == "input.month":
            return str(ctx["input"])[4:6]
        if re.match(r"^input\.\d+$", ref):
            parts = re.split(r"[,\s]+", str(ctx["input"]))
            i = int(ref[6:])
            return parts[i] if i < len(parts) else None
        if ref.startswith("col."):
            return (ctx.get("extra") or {}).get(ref[4:])
        if ref.startswith("opt."):
            return ctx["opt"].get(ref[4:])
        if ref.startswith("@"):
            sid, _, keys = ref[1:].partition(":")
            return pick_chain(ctx["steps"].get(sid), keys.split("|"))
        return None

    m = re.match(r"^\{([^{}]+)\}$", tpl)
    if m:
        r = one(m.group(1))
        return None if r == "" else r

    def sub(mm):
        r = one(mm.group(1))
        return "" if r is None else str(r)

    s = re.sub(r"\{([^{}]+)\}", sub, tpl)
    return None if s == "" else s


def cond(row, c):
    v = row.get(c["col"])
    s = "" if v is None else str(v)
    n = _to_num(v, r"[,%원\s]")
    op = c["op"]
    val = c.get("value")
    if op == "eq":
        return s == str(val)
    if op == "ne":
        return s != str(val)
    if op == "contains":
        return str(val) in s
    if op == "notcontains":
        return str(val) not in s
    if op == "gt":
        return n is not None and n > float(val)
    if op == "ge":
        return n is not None and n >= float(val)
    if op == "lt":
        return s != "" and n is not None and n < float(val)
    if op == "le":
        return s != "" and n is not None and n <= float(val)
    if op == "empty":
        return s == ""
    if op == "notempty":
        return s != ""
    if op == "regex":
        return re.search(val, s) is not None
    if op == "in":
        return s in str(val).split("|")
    return False


# ───────── CSV ─────────
def _detect_delim(head):
    counts = {",": 0, "\t": 0, ";": 0}
    q = False
    for ch in head:
        if ch == '"':
            q = not q
        elif not q and ch in counts:
            counts[ch] += 1
    best = sorted(counts.items(), key=lambda kv: -kv[1])[0]
    return best[0] if best[1] > 0 else ","


def parse_csv(text):
    src = text.lstrip("\ufeff")
    d = _detect_delim(re.split(r"\r?\n", src, maxsplit=1)[0])
    rows, row, cell, q, i = [], [], "", False, 0
    while i < len(src):
        ch = src[i]
        if q:
            if ch == '"':
                if i + 1 < len(src) and src[i + 1] == '"':
                    cell += '"'
                    i += 1
                else:
                    q = False
            else:
                cell += ch
        elif ch == '"':
            q = True
        elif ch == d:
            row.append(cell)
            cell = ""
        elif ch in "\r\n":
            if ch == "\r" and i + 1 < len(src) and src[i + 1] == "\n":
                i += 1
            row.append(cell)
            cell = ""
            if any(c != "" for c in row):
                rows.append(row)
            row = []
        else:
            cell += ch
        i += 1
    row.append(cell)
    if any(c != "" for c in row):
        rows.append(row)
    return rows


def _csv_esc(v):
    s = "" if v is None else str(v)
    if re.match(r"^[=+\-@]", s) and not re.match(r"^[+-]?\d[\d,.\s-]*$", s):
        s = "'" + s
    return '"' + s.replace('"', '""') + '"' if re.search(r'[",\r\n]', s) else s


def to_csv(columns, rows):
    lines = [",".join(_csv_esc(c) for c in columns)]
    for r in rows:
        lines.append(",".join(_csv_esc(r.get(c)) for c in columns))
    return "\ufeff" + "\r\n".join(lines) + "\r\n"


# ───────── 입력 읽기 ─────────
BIN_EXT = {".png", ".jpg", ".jpeg", ".webp", ".pdf", ".gif", ".bmp", ".tif", ".tiff", ".mp3", ".wav", ".m4a", ".docx"}


def _normalize_ok(inp, v):
    try:
        NORMALIZERS[inp.get("normalize", "none")](v)
        return True
    except ValueError:
        return False


def read_items(recipe, positional, values, stdin_text):
    inp = recipe.get("input") or {"type": "none"}
    t = inp.get("type")
    if t == "none":
        return [{"raw": "", "label": ""}]
    if t == "text":
        if values.get("text") is not None:
            text = values["text"]
        elif positional and positional[0] == "-":
            text = stdin_text()
        elif positional and os.path.exists(positional[0]):
            with open(positional[0], encoding="utf-8") as fh:
                text = fh.read()
        else:
            text = " ".join(positional)
        return [{"raw": text, "label": re.sub(r"\s+", " ", text[:30])}]
    out = []
    if t == "file":
        for p in positional:
            if not os.path.exists(p):
                out.append({"raw": p, "label": p, "error": "파일을 찾을 수 없습니다"})
            elif os.path.isdir(p):
                for f in sorted(os.listdir(p)):
                    if os.path.splitext(f)[1].lower() in BIN_EXT:
                        out.append({"raw": os.path.join(p, f), "label": f})
            else:
                out.append({"raw": p, "label": os.path.basename(p)})
        return out
    for a in positional:
        if a == "-" or os.path.isfile(a):
            if a == "-":
                text = stdin_text()
            else:
                with open(a, encoding="utf-8-sig") as fh:
                    text = fh.read()
            ext = os.path.splitext(a)[1].lower()
            first = re.split(r"\r?\n", text, maxsplit=1)[0]
            if t == "csv" and (ext in (".csv", ".tsv") or re.search(r"[,\t]", first)):
                rows = parse_csv(text)
                if not rows:
                    continue
                head = [h.strip() for h in rows[0]]
                want = [x for x in [values.get("col"), inp.get("column")] + list(inp.get("alias", [])) if x]
                idx = next((i for i, h in enumerate(head) if h in want), -1)
                body = rows[1:]
                if idx < 0:
                    if len(head) == 1 and not values.get("col"):
                        idx = 0
                        if head[0] not in want and _normalize_ok(inp, head[0]):
                            body = rows
                    else:
                        out.append({"raw": "", "label": a, "error": "CSV 에서 '%s' 열을 찾을 수 없습니다 (열: %s)" % (want[0], ", ".join(head))})
                        continue
                for r in body:
                    v = (r[idx] if idx < len(r) else "").strip()
                    if v:
                        out.append({"raw": v, "label": v, "extra": {h: (r[i] if i < len(r) else "") for i, h in enumerate(head)}})
            else:
                for line in text.splitlines():
                    v = line.strip()
                    if v and not v.startswith("#"):
                        out.append({"raw": v, "label": v})
        else:
            out.append({"raw": a.strip(), "label": a.strip()})
    return out


# ───────── 실행 ─────────
def _done_status(v):
    return re.match(r"^(done|completed|complete|success|succeeded|finished|ready|완료)$", str(v or ""), re.I) is not None


def _fail_status(v):
    return re.match(r"^(failed|fail|error|cancelled|canceled|실패|취소)$", str(v or ""), re.I) is not None


def run_step(client, step, ctx):
    params = {k: v for k, v in (resolve_tpl(step.get("params") or {}, ctx) or {}).items() if v != ""}
    # 쉼표 등으로 받은 목록 옵션을 서버가 받는 줄바꿈 목록으로 바꾼다.
    for _k, _sep in (step.get("splitParams") or {}).items():
        if _k in params:
            params[_k] = "\n".join(x.strip() for x in str(params[_k]).split(_sep) if x.strip())
    files = resolve_tpl(step.get("files") or {}, ctx) or {}
    endpoint = resolve_tpl(step["endpoint"], ctx)
    return client.call(endpoint, method=step.get("method", "POST"), params=params, files=files,
                       json_body=step.get("body") == "json", output=step.get("output", "json"),
                       timeout=(step["timeoutMs"] / 1000) if step.get("timeoutMs") else None)


def run_poll(client, step, first, sleep):
    from urllib.parse import quote
    p = step["poll"]
    jid = pick_chain(first["data"], p.get("idFrom") or ["job_id", "jobId", "id"])
    if not jid:
        raise RuntimeError("작업 ID 를 응답에서 찾지 못했습니다")
    for _ in range(p.get("maxTries", 40)):
        sleep(p.get("intervalMs", 3000) / 1000)
        st = client.call(p["statusEndpoint"].replace("{job_id}", quote(str(jid), safe="")), method="GET", output="json")
        status = pick_chain(st["data"], p.get("statusKey") or ["status", "state"])
        if _fail_status(status):
            raise RuntimeError("작업이 실패했습니다 (%s)" % status)
        if _done_status(status):
            if p.get("resultEndpoint"):
                return client.call(p["resultEndpoint"].replace("{job_id}", quote(str(jid), safe="")), method="GET", output=p.get("resultOutput", "json"))
            return st
    raise RuntimeError("작업 완료를 기다리다 시간이 초과되었습니다 (작업 ID: %s)" % jid)


def process_item(recipe, client, item, opt, outdir, sleep, write_bin):
    ctx = {"input": item["value"], "opt": opt, "steps": {}, "extra": item.get("extra")}
    cost = 0
    saved = ""
    for step in recipe["steps"]:
        w = step.get("when")
        if w:
            probe = resolve_tpl("{" + w["ref"] + "}", ctx)
            if not cond({"v": probe}, {"col": "v", "op": w["op"], "value": w.get("value")}):
                ctx["steps"][step["id"]] = None
                continue
        res = run_step(client, step, ctx)
        if step.get("poll"):
            res = run_poll(client, step, res, sleep)
        if isinstance(res.get("cost"), (int, float)):
            cost += res["cost"]
        if res.get("bytes") is not None:
            ext = step.get("saveExt") or (os.path.splitext(res["filename"])[1][1:] if res.get("filename") else "bin")
            safe = re.sub(r"[^\w가-힣.-]+", "_", str(item.get("label") or "out"))[:60]
            name = ("%s_%s.%s" % (recipe["bin"], safe, ext)).replace("..", ".")
            saved = write_bin(outdir, name, res["bytes"])
            ctx["steps"][step["id"]] = {"저장파일": saved, "파일크기": len(res["bytes"])}
        elif step.get("saveText") and res.get("data"):
            txt = pick_chain(res["data"], step["saveText"]["path"])
            safe = re.sub(r"[^\w가-힣.-]+", "_", str(item.get("label") or "out"))[:60]
            saved = write_bin(outdir, ("%s_%s.%s" % (recipe["bin"], safe, step["saveText"].get("ext", "txt"))).replace("..", "."), str(txt).encode("utf-8")) if txt else ""
            ctx["steps"][step["id"]] = {**res["data"], "저장파일": saved} if isinstance(res["data"], dict) else res["data"]
        else:
            ctx["steps"][step["id"]] = res["data"]
    return ctx, cost


def build_rows(recipe, item, ctx, cost):
    base = {} if recipe.get("noInputColumn") else {"입력값": item.get("label", item.get("value"))}

    def cols_for(scope_data, idx):
        row = {}
        for c in recipe["columns"]:
            p = c.get("path") or []
            if p and p[0] == "$input":
                v = item["value"]
            elif p and p[0] == "$cost":
                v = cost
            elif p and p[0] == "$index":
                v = idx + 1
            elif p and p[0] == "$extra":
                v = (item.get("extra") or {}).get(p[1])
            elif p and p[0] == "$const":
                v = p[1]
            elif p and p[0] == "$raw":
                v = scope_data if (scope_data is not None and recipe.get("rows") and (c.get("scope") or "item") == "item") else ctx["steps"].get(c.get("step") or recipe["steps"][-1]["id"])
            else:
                scope = c.get("scope") or ("item" if recipe.get("rows") else "root")
                src = scope_data if scope == "item" else ctx["steps"].get(c.get("step") or recipe["steps"][-1]["id"])
                if c.get("join"):
                    v = c["join"].join(x for x in (str(fmt_value(pick_chain(src, [k]), "str")) for k in p) if x != "")
                else:
                    v = pick_chain(src, p)
            row[c["name"]] = v if c.get("join") else fmt_value(v, c.get("fmt"))
            if row[c["name"]] == "" and c.get("default") is not None:
                row[c["name"]] = c["default"]
        return row

    if not recipe.get("rows"):
        return [{**base, **cols_for(None, 0)}]
    rw = recipe["rows"]
    src = ctx["steps"].get(rw.get("step") or recipe["steps"][-1]["id"])
    lst = pick_chain(src, rw["path"])
    if not isinstance(lst, list):
        if isinstance(lst, dict):
            lst = [({"_key": k, **v} if isinstance(v, dict) else {"_key": k, "_value": v}) for k, v in lst.items()]
        else:
            lst = []
    return [{**base, **cols_for(el if isinstance(el, (dict, list)) else {"_value": el}, i)} for i, el in enumerate(lst[: rw.get("max", 200)])]


def apply_flags(recipe, rows):
    flags = recipe.get("flags") or []
    if not flags:
        return
    for r in rows:
        r["플래그"] = " / ".join(f["label"] for f in flags if all(cond(r, c) for c in f["when"]))


def summarize(recipe, rows, meta):
    lines = []
    ok = [r for r in rows if not str(r.get("처리상태", "")).startswith("오류")]
    head = "총 %d건 입력, 성공 %d건, 실패 %d건, 결과 행 %d개" % (meta["inputs"], meta["okInputs"], meta["failInputs"], len(rows))
    if meta["cost"]:
        head += ", 사용 포인트 %s" % _loc(meta["cost"])
    lines.append(head)
    for s in recipe.get("summary") or []:
        t = s.get("title") or s["type"]
        col = s.get("col")
        nums = [n for n in (_to_num(r.get(col), r"[,%원\s]") for r in ok) if n is not None]
        ty = s["type"]
        if ty == "count_by":
            m = {}
            for r in ok:
                k = str(r.get(col) if r.get(col) is not None else "") or "(없음)"
                m[k] = m.get(k, 0) + 1
            lines.append("%s: %s" % (t, ", ".join("%s %d건" % (k, c) for k, c in sorted(m.items(), key=lambda kv: -kv[1]))))
        elif ty == "sum":
            lines.append("%s: %s" % (t, _loc(sum(nums))))
        elif ty == "avg":
            lines.append("%s: %s" % (t, _loc(round(sum(nums) / len(nums) * 100) / 100) if nums else "-"))
        elif ty == "min":
            lines.append("%s: %s" % (t, _loc(min(nums)) if nums else "-"))
        elif ty == "max":
            lines.append("%s: %s" % (t, _loc(max(nums)) if nums else "-"))
        elif ty == "flagged":
            lines.append("%s: %d건" % (t, len([r for r in rows if r.get("플래그")])))
        elif ty == "changed":
            lines.append("%s: %d건" % (t, len([r for r in rows if r.get("변동")])))
        elif ty == "unique":
            lines.append("%s: %d종" % (t, len(set(str(r.get(col)) for r in ok))))
    return lines


def _md_table(columns, rows):
    def cell(v):
        return str("" if v is None else v).replace("|", "\\|").replace("\r", "").replace("\n", " ")
    return "\n".join(["| " + " | ".join(columns) + " |", "| " + " | ".join("---" for _ in columns) + " |"] +
                     ["| " + " | ".join(cell(r.get(c)) for c in columns) + " |" for r in rows])


def _html_esc(s):
    return str("" if s is None else s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def render(fmt, recipe, columns, rows, summary_lines):
    if fmt == "json":
        return json.dumps({"요약": summary_lines, "결과": rows}, ensure_ascii=False, indent=2) + "\n"
    if fmt == "csv":
        return to_csv(columns, rows)
    if fmt == "html":
        return ('<!doctype html><meta charset="utf-8"><title>%s</title><style>body{font:14px/1.5 system-ui,sans-serif;margin:24px}table{border-collapse:collapse}th,td{border:1px solid #ccc;padding:4px 8px;text-align:left;vertical-align:top}th{background:#f3f4f6}</style><h1>%s</h1><ul>%s</ul><table><tr>%s</tr>%s</table>\n' % (
            _html_esc(recipe["title"]), _html_esc(recipe["title"]), "".join("<li>%s</li>" % _html_esc(l) for l in summary_lines),
            "".join("<th>%s</th>" % _html_esc(c) for c in columns),
            "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % _html_esc(r.get(c)) for c in columns) for r in rows)))
    return "# %s\n\n%s\n\n%s\n" % (recipe["title"], "\n".join("- " + l for l in summary_lines), _md_table(columns, rows))


def apply_watch(recipe, rows, state_path, save):
    w = recipe.get("watch")
    if not w:
        return
    prev = {}
    try:
        with open(state_path, encoding="utf-8") as fh:
            prev = json.load(fh)
    except (OSError, ValueError):
        pass
    nxt = dict(prev)
    for r in rows:
        if str(r.get("처리상태", "")).startswith("오류"):
            r["변동"] = ""
            continue
        key = "|".join("" if r.get(k) is None else str(r.get(k)) for k in w["key"])
        cur = {f: ("" if r.get(f) is None else r.get(f)) for f in w["fields"]}
        old = prev.get(key)
        if not old:
            r["변동"] = "신규" if (len(prev) or w.get("markFirstRun")) else "최초 기록"
        else:
            diffs = ["%s: %s → %s" % (f, old.get(f) or "(없음)", cur[f] or "(없음)") for f in w["fields"] if str(old.get(f, "")) != str(cur[f])]
            r["변동"] = "변경 (" + "; ".join(diffs) + ")" if diffs else ""
        nxt[key] = cur
    if save:
        os.makedirs(os.path.dirname(os.path.abspath(state_path)), exist_ok=True)
        with open(state_path, "w", encoding="utf-8") as fh:
            json.dump(nxt, fh, ensure_ascii=False, indent=2)


def load_dotenv(cwd, env):
    try:
        with open(os.path.join(cwd, ".env"), encoding="utf-8") as fh:
            for line in fh.read().splitlines():
                m = re.match(r"^\s*([A-Z_][A-Z0-9_]*)\s*=\s*(.*)\s*$", line)
                if m and m.group(1) not in env:
                    env[m.group(1)] = re.sub(r"^(['\"])(.*)\1$", r"\2", m.group(2))
    except OSError:
        pass


def help_text(recipe):
    o = "\n".join("  --%s <값>   %s%s" % (x["name"], x.get("help", ""), " (기본: %s)" % x["default"] if x.get("default") is not None else "")
                  for x in recipe.get("options") or [])
    return ("%s\n%s\n\n사용법: %s %s [옵션]\n\n옵션:\n%s  --out <파일>        결과 저장 (확장자 csv·json·md·html 로 형식 결정)\n"
            "  --format <형식>     csv | json | md | html (기본 md)\n  --outdir <폴더>     파일 결과(PDF·이미지 등) 저장 폴더 (기본 ./out)\n"
            "  --col <열 이름>     CSV 입력 열 이름\n  --limit <N>         앞의 N건만 처리\n  --delay <ms>        호출 사이 대기 (기본 0)\n"
            "  --state <파일>      변동 비교용 상태 파일%s\n  --no-save           상태 파일을 갱신하지 않음\n  --dry-run           호출하지 않고 요청 계획만 출력\n"
            "  --yes               %d건 초과·고비용 호출 확인\n  -h, --help          도움말\n\n환경변수: APICK_API_KEY (필수), APICK_BASE_URL (선택, https 만)\n") % (
        recipe["title"], recipe["description"], recipe["bin"], recipe.get("usage", "<입력>"), (o + "\n") if o else "",
        "" if recipe.get("watch") else " (이 도구는 사용 안 함)", COST_GUARD)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def main(recipe, argv, stdout=None, stderr=None, env=None, cwd=None, client=None, transport=None, sleep=None, stdin_text=None, write_bin=None):
    out = stdout or (lambda s: sys.stdout.write(s))
    err = stderr or (lambda s: sys.stderr.write(s))
    env = os.environ if env is None else env
    cwd = cwd or os.getcwd()
    sleep = sleep or time.sleep
    stdin_text = stdin_text or (lambda: sys.stdin.read())
    ap = _Parser(add_help=False)
    for name in ("out", "format", "outdir", "col", "limit", "delay", "state", "text"):
        ap.add_argument("--" + name)
    for flag in ("no-save", "dry-run", "yes"):
        ap.add_argument("--" + flag, action="store_true")
    ap.add_argument("-h", "--help", action="store_true")
    for o in recipe.get("options") or []:
        ap.add_argument("--" + o["name"])
    ap.add_argument("positionals", nargs="*")
    try:
        ns = ap.parse_args(argv)
    except ValueError as e:
        err("옵션 오류: %s\n" % e)
        return 2
    v = {k.replace("_", "-"): val for k, val in vars(ns).items()}
    if v.get("help"):
        out(help_text(recipe))
        return 0
    opt = {}
    for o in recipe.get("options") or []:
        val = v.get(o["name"])
        if val is None:
            val = o.get("default")
        if val is None and o.get("required"):
            err("--%s 값이 필요합니다.\n" % o["name"])
            return 2
        if val is not None and o.get("normalize"):
            try:
                val = NORMALIZERS[o["normalize"]](str(val))
            except ValueError as e:
                err("--%s: %s\n" % (o["name"], e))
                return 2
        if val is not None and o.get("choices") and str(val) not in o["choices"]:
            err("--%s 은(는) %s 중 하나여야 합니다.\n" % (o["name"], " | ".join(o["choices"])))
            return 2
        opt[o["name"]] = None if val is None else str(val)
    fmt = v.get("format") or (os.path.splitext(v["out"])[1][1:].lower() if v.get("out") else "") or recipe.get("defaultFormat") or "md"
    if fmt not in ("csv", "json", "md", "html"):
        err("--format 은 csv, json, md, html 중 하나여야 합니다.\n")
        return 2
    try:
        items = read_items(recipe, v["positionals"], v, stdin_text)
    except Exception as e:
        err("입력을 읽지 못했습니다: %s\n" % e)
        return 2
    if v.get("limit"):
        try:
            n = int(v["limit"])
            assert n >= 1
        except Exception:
            err("--limit 은 1 이상의 정수여야 합니다.\n")
            return 2
        items = items[:n]
    if not items:
        err("처리할 입력이 없습니다. 사용법: %s %s\n" % (recipe["bin"], recipe.get("usage", "<입력>")))
        return 2
    norm = NORMALIZERS[(recipe.get("input") or {}).get("normalize", "none")]
    for it in items:
        if it.get("error"):
            continue
        try:
            it["value"] = it["raw"] if recipe["input"]["type"] == "file" else norm(str(it["raw"]))
        except ValueError as e:
            it["error"] = str(e)
    valid = [i for i in items if not i.get("error")]
    calls_per = len([s for s in recipe["steps"] if not s.get("when")]) or 1
    total_calls = len(valid) * calls_per
    if v.get("dry-run"):
        out("[dry-run] 입력 %d건 (유효 %d건), 예상 호출 %d회. 실제 호출은 하지 않습니다.\n" % (len(items), len(valid), total_calls))
        for it in valid[:3]:
            ctx = {"input": it["value"], "opt": opt, "steps": {}, "extra": it.get("extra")}
            for s in recipe["steps"]:
                out("  %s %s %s%s\n" % (s.get("method", "POST"), resolve_tpl(s["endpoint"], ctx), _compact(resolve_tpl(s.get("params") or {}, ctx)),
                                       (" files=" + _compact(resolve_tpl(s["files"], ctx))) if s.get("files") else ""))
        for it in [i for i in items if i.get("error")]:
            out("  입력 오류: %s — %s\n" % (it["label"], it["error"]))
        return 0
    if (total_calls > COST_GUARD or recipe.get("highCost")) and not v.get("yes"):
        err("%s%d회 호출 시 포인트가 차감됩니다. 계속하려면 --yes 를 붙이세요. (먼저 --dry-run 으로 확인할 수 있습니다)\n" % (
            "이 도구는 건당 포인트 소모가 큽니다. " if recipe.get("highCost") else "", total_calls))
        return 2
    load_dotenv(cwd, env)
    try:
        client = client or ApickClient(api_key=env.get("APICK_API_KEY"), base_url=env.get("APICK_BASE_URL") or "https://apick.app", transport=transport, sleep=sleep)
    except ApickError as e:
        err("%s\n" % e)
        return 2
    outdir = v.get("outdir") or os.path.join(cwd, "out")

    def _write_bin(d, name, data):
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, name)
        with open(p, "wb") as fh:
            fh.write(data)
        return p

    write_bin = write_bin or _write_bin
    delay = float(v.get("delay") or 0) or 0
    rows, ok_inputs, fail_inputs, cost = [], 0, 0, 0
    base_cols = [] if recipe.get("noInputColumn") else ["입력값"]
    for i, it in enumerate(items):
        if it.get("error"):
            fail_inputs += 1
            rows.append({**({} if recipe.get("noInputColumn") else {"입력값": it["label"]}), "처리상태": "오류: " + it["error"]})
            continue
        if i > 0 and delay:
            sleep(delay / 1000)
        try:
            ctx, c = process_item(recipe, client, it, opt, outdir, sleep, write_bin)
            cost += c
            made = build_rows(recipe, it, ctx, c)
            for r in made:
                r["처리상태"] = "완료"
            if not made:
                made.append({**({} if recipe.get("noInputColumn") else {"입력값": it["label"]}), "처리상태": "완료 (결과 없음)"})
            rows.extend(made)
            ok_inputs += 1
        except Exception as e:
            fail_inputs += 1
            rows.append({**({} if recipe.get("noInputColumn") else {"입력값": it["label"]}), "처리상태": "오류: %s" % e})
    apply_flags(recipe, rows)
    state_path = v.get("state") or os.path.join(cwd, ".apick-state", recipe["bin"] + ".json")
    apply_watch(recipe, rows, state_path, not v.get("no-save"))
    columns = base_cols + [c["name"] for c in recipe["columns"]]
    if recipe.get("flags"):
        columns.append("플래그")
    if recipe.get("watch"):
        columns.append("변동")
    columns.append("처리상태")
    summary_lines = summarize(recipe, rows, {"inputs": len(items), "okInputs": ok_inputs, "failInputs": fail_inputs, "cost": cost})
    text = render(fmt, recipe, columns, rows, summary_lines)
    if v.get("out"):
        d = os.path.dirname(os.path.abspath(v["out"]))
        os.makedirs(d, exist_ok=True)
        with open(v["out"], "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        out("\n".join(summary_lines) + "\n결과를 %s 에 저장했습니다.\n" % v["out"])
    else:
        out(text)
    return 1 if fail_inputs and not ok_inputs else 0
