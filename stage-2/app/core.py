"""HTTP request handling for the Exposure service (Stage 2).

Pure in-memory business logic: this module knows nothing about HTTP or
persistence. The HTTP layer (server.py) hands it parsed bodies and returns its
(status, body) tuples.

Order of checks on every request (spec §4):
  token -> caller may -> ids in path -> body -> repeated key (idempotency) ->
  stale_time -> state the request needs.
"""
from __future__ import annotations

import json
import re
import threading
from typing import Any

# --- patterns -----------------------------------------------------------------

PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
ECOSYSTEMS = ("plain", "wren", "heron", "crane")
ECOSYSTEM_SET = frozenset(ECOSYSTEMS)

_N = r"(?:0|[1-9][0-9]{0,8})"                   # a number (non-negative, ≤ 9 digits, no leading zero)
_WREN = re.compile(rf"({_N})\.({_N})\.({_N})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")
_HERON = re.compile(rf"(?:({_N})!)?({_N}(?:\.{_N}){{0,4}})(?:(a|b|rc)({_N})|\.(post|dev)({_N}))?")
_CRANE = re.compile(rf"(?:({_N}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
_PLAIN = re.compile(rf"({_N})\.({_N})\.({_N})")

MAX_VERSION_LEN = 64
FIX_BY_BAND = ((90, 7), (70, 30), (40, 90), (0, 180))


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message

    def body(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}


# --- field validators ----------------------------------------------------------

def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _plain(text: Any):
    if not isinstance(text, str) or not _PLAIN.fullmatch(text):
        return None
    return tuple(int(p) for p in text.split("."))


def _wren(text: Any):
    if not isinstance(text, str) or len(text) > MAX_VERSION_LEN:
        return None
    found = _WREN.fullmatch(text)
    if not found:
        return None
    core = tuple(int(n) for n in found.groups()[:3])
    pre = found.group(4)
    if pre is None:
        return core, 1, ()
    ids = []
    for identifier in pre.split("."):
        if identifier.isdigit():
            if not re.fullmatch(_N, identifier):
                return None
            ids.append((1, int(identifier)))
        else:
            ids.append((0, identifier))
    return core, 0, tuple(ids)


_HERON_RANK = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}


def _heron(text: Any):
    if not isinstance(text, str) or len(text) > MAX_VERSION_LEN:
        return None
    found = _HERON.fullmatch(text)
    if not found:
        return None
    epoch, release, pre, pre_n, other, other_n = found.groups()
    numbers = [int(n) for n in release.split(".")]
    numbers = numbers + [0] * (5 - len(numbers))
    kind, n = (pre, pre_n) if pre else (other, other_n)
    kind_key = {"post": "post", "dev": "dev", "a": "a", "b": "b", "rc": "rc"}.get(kind)
    rank = _HERON_RANK[kind_key] if kind_key else 4
    return int(epoch or 0), tuple(numbers), rank, int(n or 0)


def _crane_part(text: str) -> tuple:
    """A comparable key for one crane part (upstream or revision)."""
    runs = []
    i = 0
    while i < len(text):
        non_digit = ""
        while i < len(text) and not text[i].isdigit():
            non_digit += text[i]
            i += 1
        digits = ""
        while i < len(text) and text[i].isdigit():
            digits += text[i]
            i += 1
        if non_digit or digits:
            runs.append((non_digit, int(digits) if digits else 0))
    return tuple(runs)


def _crane(text: Any):
    if not isinstance(text, str) or len(text) > MAX_VERSION_LEN:
        return None
    found = _CRANE.fullmatch(text)
    if not found:
        return None
    epoch, upstream, revision = found.groups()
    # a run of digits in upstream or revision may be at most 9 digits long
    if re.search(r"[0-9]{10}", upstream):
        return None
    if revision is not None and re.search(r"[0-9]{10}", revision):
        return None
    return int(epoch or 0), _crane_part(upstream), _crane_part(revision or "0")


_ORDER_FUNCS = {"plain": _plain, "wren": _wren, "heron": _heron, "crane": _crane}


def order(ecosystem: str, text: Any):
    """Parse a version of `ecosystem` into a comparable key, or raise ValueError."""
    if ecosystem not in _ORDER_FUNCS:
        raise ValueError(f"unknown ecosystem: {ecosystem!r}")
    found = _ORDER_FUNCS[ecosystem](text)
    if found is None:
        raise ValueError(f"not a {ecosystem} version: {text!r}")
    return found


def same(ecosystem: str, a: str, b: str) -> bool:
    try:
        ka = order(ecosystem, a)
        kb = order(ecosystem, b)
    except ValueError:
        return False
    if ecosystem == "crane":
        return _compare_crane_keys(ka, kb) == 0
    return ka == kb


def newer(ecosystem: str, a: str, b: str) -> bool:
    try:
        ka = order(ecosystem, a)
        kb = order(ecosystem, b)
    except ValueError:
        return False
    if ecosystem == "crane":
        return _compare_crane_keys(ka, kb) > 0
    return ka > kb


def older(ecosystem: str, a: str, b: str) -> bool:
    try:
        ka = order(ecosystem, a)
        kb = order(ecosystem, b)
    except ValueError:
        return False
    if ecosystem == "crane":
        return _compare_crane_keys(ka, kb) < 0
    return ka < kb


def _compare_non_digit_run(a: str, b: str) -> int:
    """Compare two crane non-digit runs (spec stage 2, Versions, crane).

    Rank order: `~` < end-of-run < letters < `.` < `+`; letters compare as strings.
    """
    def rank(ch):
        if ch is None:
            return 1  # end of a run
        if ch == "~":
            return 0
        if ch == ".":
            return 3
        if ch == "+":
            return 4
        return 2  # letter

    i = 0
    while i < max(len(a), len(b)):
        ca = a[i] if i < len(a) else None
        cb = b[i] if i < len(b) else None
        sa, sb = rank(ca), rank(cb)
        if sa != sb:
            return -1 if sa < sb else 1
        if sa == 2:  # letters
            if ca != cb:
                return -1 if ca < cb else 1
        i += 1
    return 0


def _compare_crane_keys(a, b) -> int:
    """Compare the two parsed crane keys: (epoch, upstream, revision)."""
    if a[0] != b[0]:
        return -1 if a[0] < b[0] else 1
    c = _compare_crane_part(a[1], b[1])
    if c:
        return c
    c = _compare_crane_part(a[2], b[2])
    return c


def _compare_crane_part(a, b) -> int:
    """Compare two crane parts (upstream or revision)."""
    ra, rb = a, b
    # both are pre-split run tuples of (non-digit-string, digit-value)
    n = max(len(ra), len(rb))
    for i in range(n):
        na = ra[i] if i < len(ra) else ("", 0)
        nb = rb[i] if i < len(rb) else ("", 0)
        c = _compare_non_digit_run(na[0], nb[0])
        if c:
            return c
        if na[1] != nb[1]:
            return -1 if na[1] < nb[1] else 1
    return 0


def _compare_crane(text_a, text_b, ecosystem="crane"):  # pylint: disable=unused-argument
    """Compare two crane versions: -1/0/1."""
    def crane_parts(text):
        found = _CRANE.fullmatch(text)
        if not found:
            return None
        epoch, upstream, revision = found.groups()
        if epoch is None and upstream is None:
            return None
        epoch_n = int(epoch or 0)
        up_key = _crane_part(upstream)
        rev_key = _crane_part(revision or "0")
        # also reject digit runs over 9 digits
        if re.search(r"[0-9]{10}", upstream):
            return None
        if revision and re.search(r"[0-9]{10}", revision):
            return None
        return (epoch_n, up_key, rev_key)

    pa = crane_parts(text_a)
    pb = crane_parts(text_b)
    if pa is None or pb is None:
        return None
    if pa[0] != pb[0]:
        return -1 if pa[0] < pb[0] else 1
    c = _compare_crane_part(pa[1], pb[1])
    if c:
        return c
    c = _compare_crane_part(pa[2], pb[2])
    return c


def in_ranges(ecosystem: str, version: str, ranges: list) -> bool:
    """Whether `version` lies inside any of `ranges` (spec §3)."""
    v = order(ecosystem, version)
    for r in ranges:
        if r["introduced"] is not None:
            intro = r["introduced"]
            if intro is None:
                pass
            elif not _at_least(ecosystem, version, intro):
                continue
        if r["fixed"] is not None:
            fix = r["fixed"]
            if fix is not None and not _strictly_older(ecosystem, version, fix):
                continue
        return True
    return False


def _at_least(ecosystem, version, other) -> bool:
    """True iff `version` is at least `other` (>=, same ecosystem)."""
    return newer(ecosystem, version, other) or same(ecosystem, version, other)


def _strictly_older(ecosystem, version, other) -> bool:
    """True iff `version` is strictly older than `other` (<, same ecosystem)."""
    return newer(ecosystem, other, version)


def fix_by_for(opened_day: int, severity: int) -> int:
    for floor, days in FIX_BY_BAND:
        if severity >= floor:
            return opened_day + days
    return opened_day + 180


def weight_of(criticality: int, severity: int, exploited_day: int | None,
              day: int, fix_by: int) -> int:
    exploited = exploited_day is not None and exploited_day <= day
    late = day > fix_by
    return criticality * severity * (10 if exploited else 1) * (5 if late else 1)


# --- field validators ----------------------------------------------------------

def _name(field: str, text: Any) -> str:
    if not isinstance(text, str) or not PACKAGE_RE.match(text):
        raise ApiError(422, "validation_failed", f"{field} is not a valid package name")
    return text


def _id(field: str, text: Any) -> str:
    if not isinstance(text, str) or not ID_RE.match(text):
        raise ApiError(422, "validation_failed", f"{field} is not a valid id")
    return text


def _day(value: Any) -> int:
    if not _is_int(value) or value < 0:
        raise ApiError(422, "validation_failed", "day must be an integer of 0 or more")
    return value


def _criticality(value: Any) -> int:
    if not _is_int(value) or not 1 <= value <= 5:
        raise ApiError(422, "validation_failed", "criticality must be an integer from 1 to 5")
    return value


def _windows(value: Any) -> list[int]:
    if (not isinstance(value, list) or not value or len(value) > 7
            or any(not _is_int(w) or not 0 <= w <= 6 for w in value)):
        raise ApiError(422, "validation_failed",
                       "windows must be a non-empty list of distinct integers from 0 to 6")
    if len(set(value)) != len(value):
        raise ApiError(422, "validation_failed", "windows must be distinct")
    return sorted(value)


def _ecosystem(value: Any, field: str = "ecosystem") -> str:
    if value is None:
        return "plain"
    if value not in ECOSYSTEM_SET:
        raise ApiError(422, "validation_failed",
                       f"{field} must be one of plain, wren, heron or crane")
    return value


def _version(text: Any, ecosystem: str, field: str = "version") -> str:
    if not isinstance(text, str):
        raise ApiError(422, "validation_failed", f"{field} is not a valid version")
    try:
        order(ecosystem, text)
    except ValueError:
        raise ApiError(422, "validation_failed", f"{field} is not a {ecosystem} version")
    return text


def _ranges(value: Any, ecosystem: str) -> list[dict]:
    if not isinstance(value, list) or not 1 <= len(value) <= 10:
        raise ApiError(422, "validation_failed", "ranges must hold 1 to 10 ranges")
    out: list[dict] = []
    for spec in value:
        if not isinstance(spec, dict) or set(spec) != {"introduced", "fixed"}:
            raise ApiError(422, "validation_failed",
                           "a range must carry exactly introduced and fixed")
        introduced, fixed = spec["introduced"], spec["fixed"]
        if introduced is not None:
            _version(introduced, ecosystem, "introduced")
        if fixed is not None:
            _version(fixed, ecosystem, "fixed")
        if introduced is not None and fixed is not None:
            if not newer(ecosystem, fixed, introduced):
                raise ApiError(422, "validation_failed",
                               "introduced must be older than fixed")
        out.append({"introduced": introduced, "fixed": fixed})
    return out


def _severity(value: Any) -> int:
    if not _is_int(value) or not 0 <= value <= 100:
        raise ApiError(422, "validation_failed", "severity must be an integer from 0 to 100")
    return value


def _likelihood(value: Any) -> int:
    if not _is_int(value) or not 0 <= value <= 1000:
        raise ApiError(422, "validation_failed",
                       "likelihood must be an integer from 0 to 1000")
    return value


def _token(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ApiError(422, "validation_failed", f"{field} must be a non-empty string")
    return value


def _idempotent_key(headers: dict) -> str:
    raw = headers.get("idempotency-key")
    if raw is None:
        raise ApiError(422, "validation_failed", "missing Idempotency-Key header")
    if not isinstance(raw, str) or not 1 <= len(raw) <= 200:
        raise ApiError(422, "validation_failed",
                       "Idempotency-Key must be a string of 1 to 200 characters")
    return raw


# --- the service ----------------------------------------------------------------

class Service:
    """The whole service: state plus every endpoint's logic."""

    def __init__(self):
        self.lock = threading.Lock()
        self.teams: list[dict] = []
        self.team_ids: set[str] = set()
        self.deployments: dict[str, dict] = {}
        self.feed_token = ""
        self.scanner_token = ""
        self.ops_token = ""
        self._retired_tokens: list[str] = []
        self.releases: dict[tuple[str, str, Any], dict] = {}   # (ecosystem, package, key) -> record
        self.advisories: dict[str, dict] = {}
        self.plans: dict[int, dict] = {}
        self.exposures: dict[str, dict[str, dict]] = {}
        self.yanks: dict[tuple[str, str, Any], dict] = {}      # (ecosystem, package, key) -> record
        self.freezes: dict[str, list[dict]] = {}
        self.idempotency: dict[tuple[str, str], dict] = {}
        self.max_day = 0

    # ---- snapshot -------------------------------------------------------------

    def snapshot(self) -> dict:
        return {
            "teams": [dict(t) for t in self.teams],
            "deployments": [self._deployment_record(d) for d in self.deployments.values()],
            "feed_token": self.feed_token,
            "scanner_token": self.scanner_token,
            "ops_token": self.ops_token,
            "retired_tokens": list(self._retired_tokens),
            "releases": [dict(r) for r in self.releases.values()],
            "advisories": [dict(a, ranges=[dict(r) for r in a["ranges"]])
                           for a in self.advisories.values()],
            "exposures": {
                d_id: [{"advisory_id": aid, "ecosystem": rec["ecosystem"],
                        "package": rec["package"], "version": rec["version"],
                        "opened_day": rec["opened_day"], "fix_by": rec["fix_by"]}
                       for aid, rec in sorted(rec.items())]
                for d_id, rec in self.exposures.items()
            },
            "plans": [{"day": p["day"], "slots": p["slots"],
                       "upgrades": [dict(u) for u in p["upgrades"]]}
                      for d, p in sorted(self.plans.items())],
            "yanks": [dict(y) for y in self.yanks.values()],
            "freezes": {d_id: [dict(f) for f in fr]
                        for d_id, fr in self.freezes.items()},
            "idempotency": [
                {"caller": r["caller"], "key": r["key"], "path": r["path"],
                 "body": json.loads(json.dumps(r["body"])),
                 "status": r["status"],
                 "response": json.loads(json.dumps(r["response"]))}
                for r in self.idempotency.values()
            ],
            "max_day": self.max_day,
        }

    def replace(self, snap: dict) -> None:
        self.teams = [dict(t) for t in snap["teams"]]
        self.team_ids = {t["team_id"] for t in self.teams}
        self.deployments = {}
        for raw in snap["deployments"]:
            d = dict(raw)
            d["packages"] = [dict(p) for p in raw.get("packages", [])]
            d["windows"] = sorted(raw["windows"])
            d["ecosystem"] = d.get("ecosystem", "plain")  # never set; kept for safety
            self.deployments[d["deployment_id"]] = d
        self.feed_token = snap["feed_token"]
        self.scanner_token = snap["scanner_token"]
        self.ops_token = snap["ops_token"]
        self._retired_tokens = list(snap.get("retired_tokens", []))
        self.releases = {}
        for r in snap["releases"]:
            ecosystem = r.get("ecosystem", "plain")
            key = order(ecosystem, r["version"])
            self.releases[(ecosystem, r["package"], key)] = {
                "ecosystem": ecosystem, "package": r["package"],
                "version": r["version"], "day": r["day"],
            }
        self.advisories = {}
        for raw in snap["advisories"]:
            a = dict(raw)
            a["ecosystem"] = a.get("ecosystem", "plain")
            a["ranges"] = [dict(r) for r in raw["ranges"]]
            self.advisories[a["advisory_id"]] = a
        self.exposures = {}
        for d_id, recs in snap.get("exposures", {}).items():
            self.exposures[d_id] = {}
            if isinstance(recs, dict):
                # _validate_import returns {d_id: {advisory_id: record}}
                for a_id, rec in recs.items():
                    self.exposures[d_id][a_id] = {
                        "ecosystem": rec.get("ecosystem", "plain"),
                        "package": rec["package"], "version": rec["version"],
                        "opened_day": rec["opened_day"], "fix_by": rec["fix_by"],
                    }
            else:
                for rec in recs:
                    self.exposures[d_id][rec["advisory_id"]] = {
                        "ecosystem": rec.get("ecosystem", "plain"),
                        "package": rec["package"], "version": rec["version"],
                        "opened_day": rec["opened_day"], "fix_by": rec["fix_by"],
                    }
        self.plans = {}
        for p in snap["plans"]:
            upgrades = []
            for u in p["upgrades"]:
                upgrades.append({
                    "deployment_id": u["deployment_id"],
                    "ecosystem": u.get("ecosystem", "plain"),
                    "package": u["package"], "version": u["version"],
                })
            self.plans[p["day"]] = {"day": p["day"], "slots": p["slots"], "upgrades": upgrades}
        self.yanks = {}
        for y in snap.get("yanks", []):
            ecosystem = y.get("ecosystem", "plain")
            key = order(ecosystem, y["version"])
            self.yanks[(ecosystem, y["package"], key)] = {
                "ecosystem": ecosystem, "package": y["package"],
                "version": y["version"], "day": y["day"],
            }
        self.freezes = {}
        for d_id, recs in snap.get("freezes", {}).items():
            self.freezes[d_id] = [dict(f) for f in recs]
        self.idempotency = {}
        for rec in snap.get("idempotency", []):
            self.idempotency[(rec["caller"], rec["key"])] = {
                "caller": rec["caller"], "key": rec["key"], "path": rec["path"],
                "body": json.loads(json.dumps(rec["body"])),
                "status": rec["status"],
                "response": json.loads(json.dumps(rec["response"])),
            }
        self.max_day = snap["max_day"]

    # ---- caller resolution -----------------------------------------------------

    def caller_for(self, token: str):
        if self.feed_token and token == self.feed_token:
            return "feed", None
        if self.scanner_token and token == self.scanner_token:
            return "scanner", None
        if self.ops_token and token == self.ops_token:
            return "ops", None
        for team in self.teams:
            if team["token"] == token:
                return "team:" + team["team_id"], team["team_id"]
        return None

    def _deployment_record(self, d: dict) -> dict:
        return {
            "deployment_id": d["deployment_id"],
            "team_id": d["team_id"],
            "criticality": d["criticality"],
            "windows": list(d["windows"]),
            "packages": [dict(p) for p in d["packages"]],
            "last_scan_day": d["last_scan_day"],
        }

    def deployment_body(self, d: dict) -> dict:
        return {"deployment": self._deployment_record(d)}

    def _advisory_body(self, a: dict) -> dict:
        return {"advisory": {
            "advisory_id": a["advisory_id"], "ecosystem": a["ecosystem"],
            "package": a["package"],
            "ranges": [dict(r) for r in a["ranges"]],
            "severity": a["severity"], "likelihood": a["likelihood"],
            "published_day": a["published_day"],
            "exploited_day": a["exploited_day"],
        }}

    def _all_tokens_held(self) -> set:
        tokens = {self.feed_token, self.scanner_token, self.ops_token}
        tokens.update(t["token"] for t in self.teams)
        return {t for t in tokens if t}

    def _rise_day(self, day: int):
        if day > self.max_day:
            self.max_day = day

    def _stale_check(self, day: int):
        if day < self.max_day:
            raise ApiError(409, "stale_time", "day is below the highest accepted day")

    # ---- helpers ----------------------------------------------------------------

    def _package_version(self, d: dict, ecosystem: str, package: str):
        for p in d["packages"]:
            if p["ecosystem"] == ecosystem and p["package"] == package:
                return p["version"]
        return None

    def _advisory_of(self, advisory_id: str) -> dict:
        return self.advisories[advisory_id]

    # ---- exposures -----------------------------------------------------------------

    def _recompute_exposures(self, deployment_id: str, day: int):
        d = self.deployments[deployment_id]
        current = self.exposures.setdefault(deployment_id, {})
        holding: dict[str, dict] = {}
        for pkg in d["packages"]:
            ecosystem, package, version = pkg["ecosystem"], pkg["package"], pkg["version"]
            for a_id, advisory in self.advisories.items():
                if advisory["ecosystem"] != ecosystem or advisory["package"] != package:
                    continue
                if in_ranges(ecosystem, version, advisory["ranges"]):
                    holding[a_id] = {"ecosystem": ecosystem, "package": package,
                                     "version": version}
        for a_id in list(current):
            if a_id not in holding:
                del current[a_id]
        for a_id, info in holding.items():
            advisory = self.advisories[a_id]
            if a_id in current:
                current[a_id]["version"] = info["version"]
                current[a_id]["package"] = info["package"]
                current[a_id]["ecosystem"] = info["ecosystem"]
            else:
                current[a_id] = {
                    "ecosystem": info["ecosystem"], "package": info["package"],
                    "version": info["version"], "opened_day": day,
                    "fix_by": fix_by_for(day, advisory["severity"]),
                }
        if not current:
            self.exposures.pop(deployment_id, None)

    def _open_at_publication(self, advisory: dict):
        for d_id, d in list(self.deployments.items()):
            if any(p["ecosystem"] == advisory["ecosystem"] and p["package"] == advisory["package"]
                   for p in d["packages"]):
                self._recompute_exposures(d_id, advisory["published_day"])

    # ---- plans ---------------------------------------------------------------------

    def _closing_versions(self, ecosystem: str, package: str, running: str,
                          advisory: dict) -> list[str]:
        """Released versions (of the same ecosystem and package) newer than `running` that
        close this exposure and are not yanked."""
        out = []
        for (eco, pkg, _key), release in self.releases.items():
            if eco != ecosystem or pkg != package:
                continue
            candidate = release["version"]
            if same(ecosystem, candidate, running):
                continue
            if not newer(ecosystem, candidate, running):
                continue
            if (ecosystem, package, order(ecosystem, candidate)) in self.yanks:
                continue
            if not in_ranges(ecosystem, candidate, advisory["ranges"]):
                out.append(release)
        out.sort(key=lambda r: (order(ecosystem, r["version"]), r["day"]))
        return out

    def _slots_for(self, upgrades: list[dict]) -> int:
        """The slots these upgrades take (spec stage 2, Plans)."""
        slots: dict[tuple, object] = {}
        for u in upgrades:
            if u["ecosystem"] == "plain":
                slots[("plain", u["deployment_id"], u["package"])] = None
            else:
                key = order(u["ecosystem"], u["version"])
                slots[(u["ecosystem"], u["package"], key)] = None
        return len(slots)

    def _plan_policy(self, day: int, slots: int) -> list[dict]:
        upgrades: list[dict] = []
        done: set[tuple[str, str]] = set()   # (deployment_id, package)
        candidates = []
        for d_id, rec in self.exposures.items():
            d = self.deployments.get(d_id)
            if d is None:
                continue
            if day % 7 not in d["windows"]:
                continue
            if self._frozen(d_id, day):
                continue
            for a_id, rec_exp in rec.items():
                advisory = self.advisories.get(a_id)
                if advisory is None:
                    continue
                ecosystem, package = rec_exp["ecosystem"], rec_exp["package"]
                running = rec_exp["version"]
                closing = self._closing_versions(ecosystem, package, running, advisory)
                if not closing:
                    continue
                w = weight_of(d["criticality"], advisory["severity"],
                             advisory["exploited_day"], day, rec_exp["fix_by"])
                candidates.append((-w, d_id, a_id, ecosystem, package, running))
        candidates.sort(key=lambda c: (c[0], c[1], c[2]))
        used_slots = 0
        for _neg_w, d_id, a_id, ecosystem, package, running in candidates:
            pair = (d_id, package)
            if pair in done:
                continue
            advisory = self.advisories[a_id]
            closing = self._closing_versions(ecosystem, package, running, advisory)
            if not closing:
                continue
            # try candidates in "oldest closing version first" order; stop if the slot count
            # would exceed slots
            for release in closing:
                candidate = {"deployment_id": d_id, "ecosystem": ecosystem,
                             "package": package, "version": release["version"]}
                # check whether adding this upgrade would exceed slots
                new_upgrades = upgrades + [candidate]
                if self._slots_for(new_upgrades) > slots:
                    continue
                # apply the oldest closing version that fits
                upgrades.append(candidate)
                done.add(pair)
                break
            # Note: if no closing version fits within slots, the exposure is passed over
            # (the rule-4 audit rejects the plan only if a further upgrade would close
            # an open exposure — here the exposure that could be closed needs a slot
            # the plan has not; this is the starting-policy answer)
        return upgrades

    def _frozen(self, deployment_id: str, day: int) -> bool:
        for f in self.freezes.get(deployment_id, []):
            if f["from"] <= day <= f["until"]:
                return True
        return False

    # ---- idempotency wrapper -----------------------------------------------------

    def _with_idempotency(self, caller_id, path, body, headers, validate_body, action):
        validated = validate_body(body)
        key = _idempotent_key(headers)
        record = self.idempotency.get((caller_id, key))
        if record is not None:
            if record["path"] == path and record["body"] == body:
                return record["status"], record["response"]
            raise ApiError(409, "idempotency_key_reuse",
                           "Idempotency-Key was already used with a different request")
        try:
            status, response = action(validated)
        except ApiError as exc:
            self._record_idempotency(caller_id, key, path, body, exc.status, exc.body())
            raise exc
        self._record_idempotency(caller_id, key, path, body, status, response)
        return status, response

    def _record_idempotency(self, caller_id, key, path, body, status, response):
        self.idempotency[(caller_id, key)] = {
            "caller": caller_id, "key": key, "path": path,
            "body": json.loads(json.dumps(body)),
            "status": status,
            "response": json.loads(json.dumps(response)),
        }

    # ---- routing -------------------------------------------------------------

    def handle(self, method: str, path: str, query: dict, body: Any,
               headers: dict):
        parts = [p for p in path.split("/") if p]
        if method == "GET" and path == "/health":
            return 200, {"status": "ok"}
        if path == "/_test/reset" and method == "POST":
            return self._test_reset(body)
        if path == "/_test/export" and method == "GET":
            return self._test_export()
        if path == "/_test/import" and method == "POST":
            return self._test_import(body)

        token = self._extract_token(headers)
        caller = self.caller_for(token)
        if caller is None:
            raise ApiError(401, "unauthenticated", "missing or unknown token")
        caller_id, team_id = caller

        if parts and parts[0] == "releases":
            if method != "POST" or len(parts) != 1:
                raise ApiError(404, "not_found", "no such route")
            self._must_caller(caller_id, "feed")
            return self._post_releases(caller_id, path, body, headers)

        if parts and parts[0] == "advisories":
            if len(parts) == 1:
                if method != "POST":
                    raise ApiError(404, "not_found", "no such route")
                self._must_caller(caller_id, "feed")
                return self._post_advisories(caller_id, path, body, headers)
            if len(parts) == 2:
                if method != "GET":
                    raise ApiError(404, "not_found", "no such route")
                self._must_caller(caller_id, "ops")
                a_id = parts[1]
                if not ID_RE.match(a_id) or a_id not in self.advisories:
                    raise ApiError(404, "not_found", "unknown advisory")
                return self._get_advisory(a_id)
            if len(parts) == 3 and parts[2] == "exploited":
                if method != "POST":
                    raise ApiError(404, "not_found", "no such route")
                self._must_caller(caller_id, "feed")
                a_id = parts[1]
                if not ID_RE.match(a_id) or a_id not in self.advisories:
                    raise ApiError(404, "not_found", "unknown advisory")
                return self._post_exploited(caller_id, path, body, headers, a_id)
            raise ApiError(404, "not_found", "no such route")

        if parts and parts[0] == "yanks":
            if method != "POST" or len(parts) != 1:
                raise ApiError(404, "not_found", "no such route")
            self._must_caller(caller_id, "feed")
            return self._post_yanks(caller_id, path, body, headers)

        if parts and parts[0] == "freezes":
            if method != "POST" or len(parts) != 1:
                raise ApiError(404, "not_found", "no such route")
            if caller_id == "ops":
                pass
            elif caller_id.startswith("team:"):
                pass
            else:
                raise ApiError(403, "forbidden", "caller may not make this call")
            return self._post_freezes(caller_id, team_id, path, body, headers)

        if parts and parts[0] == "tokens":
            if method != "POST" or len(parts) != 1:
                raise ApiError(404, "not_found", "no such route")
            self._must_caller(caller_id, "ops")
            return self._post_tokens(caller_id, path, body, headers)

        if parts and parts[0] == "deployments" and len(parts) >= 2:
            d_id = parts[1]
            d = self.deployments.get(d_id)
            if d is None:
                raise ApiError(404, "not_found", "unknown deployment")
            if len(parts) == 2 and method == "GET":
                self._must_team_or_ops(caller_id, team_id, d)
                return self._get_deployment(d)
            if len(parts) == 3 and parts[2] == "scans":
                if method != "POST":
                    raise ApiError(404, "not_found", "no such route")
                self._must_caller(caller_id, "scanner")
                return self._post_scans(caller_id, path, body, headers, d)
            if len(parts) == 3 and parts[2] == "changes":
                if method != "POST":
                    raise ApiError(404, "not_found", "no such route")
                self._must_caller(caller_id, "ops")
                return self._post_changes(caller_id, path, body, headers, d)
            raise ApiError(404, "not_found", "no such route")

        if parts and parts[0] == "exposures":
            if method != "GET" or len(parts) != 1:
                raise ApiError(404, "not_found", "no such route")
            if caller_id == "ops":
                return self._get_exposures("ops", None, query)
            if caller_id.startswith("team:"):
                return self._get_exposures(caller_id, team_id, query)
            raise ApiError(403, "forbidden", "caller may not make this call")

        if parts and parts[0] == "summary":
            if method != "GET" or len(parts) != 1:
                raise ApiError(404, "not_found", "no such route")
            self._must_caller(caller_id, "ops")
            return self._get_summary()

        if parts and parts[0] == "plans":
            if method != "POST" or len(parts) != 1:
                raise ApiError(404, "not_found", "no such route")
            self._must_caller(caller_id, "ops")
            return self._post_plans(caller_id, path, body, headers)

        raise ApiError(404, "not_found", "no such route")

    # ---- caller helpers -----------------------------------------------------------

    def _must_caller(self, caller_id: str, role: str):
        if caller_id != role:
            raise ApiError(403, "forbidden", "caller may not make this call")

    def _must_team_or_ops(self, caller_id: str, team_id: str | None, d: dict):
        if caller_id == "ops":
            return
        if caller_id.startswith("team:"):
            if d["team_id"] != team_id:
                raise ApiError(404, "not_found", "unknown deployment")
            return
        raise ApiError(403, "forbidden", "caller may not make this call")

    def _extract_token(self, headers: dict) -> str:
        raw = headers.get("authorization")
        if raw is None:
            raise ApiError(401, "unauthenticated", "missing Authorization header")
        parts = raw.split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            raise ApiError(401, "unauthenticated", "malformed Authorization header")
        token = parts[1].strip()
        if not token:
            raise ApiError(401, "unauthenticated", "malformed Authorization header")
        return token

    # ---- _test endpoints ----------------------------------------------------------

    def _test_reset(self, body: Any):
        snap = self._build_reset(body)
        self._reset_state(snap)
        return 204, None

    def _test_export(self):
        return 200, {"export": self.snapshot()}

    def _test_import(self, body: Any):
        snap = self._validate_import(body)
        self.replace(snap)
        return 204, None

    def _build_reset(self, body: Any) -> dict:
        if not isinstance(body, dict):
            raise ApiError(422, "validation_failed", "body must be a JSON object")
        allowed = {"teams", "deployments", "feed_token", "scanner_token", "ops_token"}
        if set(body) != allowed:
            raise ApiError(422, "validation_failed", "reset body has unexpected fields")
        teams_raw = body["teams"]
        if not isinstance(teams_raw, list):
            raise ApiError(422, "validation_failed", "teams must be a list")
        teams, team_ids, team_tokens = [], set(), set()
        for t in teams_raw:
            if not isinstance(t, dict) or set(t) != {"team_id", "token"}:
                raise ApiError(422, "validation_failed", "a team must carry exactly team_id and token")
            team_id = _id("team_id", t["team_id"])
            token = _token(t["token"], "token")
            if team_id in team_ids:
                raise ApiError(422, "validation_failed", "team_id is not unique")
            if token in team_tokens:
                raise ApiError(422, "validation_failed", "team tokens are not unique")
            team_ids.add(team_id)
            team_tokens.add(token)
            teams.append({"team_id": team_id, "token": token})
        deployments_raw = body["deployments"]
        if not isinstance(deployments_raw, list):
            raise ApiError(422, "validation_failed", "deployments must be a list")
        deployments, deployment_ids = [], set()
        for d in deployments_raw:
            if not isinstance(d, dict) or set(d) != {"deployment_id", "team_id", "criticality", "windows"}:
                raise ApiError(422, "validation_failed",
                               "a deployment must carry exactly deployment_id, team_id, criticality, windows")
            d_id = _id("deployment_id", d["deployment_id"])
            team_id = _id("team_id", d["team_id"])
            if d_id in deployment_ids:
                raise ApiError(422, "validation_failed", "deployment_id is not unique")
            if team_id not in team_ids:
                raise ApiError(422, "validation_failed", "deployment team_id is not a listed team")
            criticality = _criticality(d["criticality"])
            windows = _windows(d["windows"])
            deployment_ids.add(d_id)
            deployments.append({
                "deployment_id": d_id, "team_id": team_id,
                "criticality": criticality, "windows": windows,
                "packages": [], "last_scan_day": None,
            })
        feed_token = _token(body["feed_token"], "feed_token")
        scanner_token = _token(body["scanner_token"], "scanner_token")
        ops_token = _token(body["ops_token"], "ops_token")
        all_tokens = [feed_token, scanner_token, ops_token] + list(team_tokens)
        if len(set(all_tokens)) != len(all_tokens):
            raise ApiError(422, "validation_failed", "tokens are not unique")
        return {
            "teams": teams, "deployments": deployments,
            "feed_token": feed_token, "scanner_token": scanner_token,
            "ops_token": ops_token,
        }

    def _reset_state(self, snap: dict):
        self.teams = [dict(t) for t in snap["teams"]]
        self.team_ids = {t["team_id"] for t in self.teams}
        self.deployments = {d["deployment_id"]: dict(d) for d in snap["deployments"]}
        self.feed_token = snap["feed_token"]
        self.scanner_token = snap["scanner_token"]
        self.ops_token = snap["ops_token"]
        self._retired_tokens = []
        self.releases = {}
        self.advisories = {}
        self.plans = {}
        self.exposures = {}
        self.yanks = {}
        self.freezes = {}
        self.idempotency = {}
        self.max_day = 0

    # ---- releases -----------------------------------------------------------------

    def _validate_release_body(self, body: Any) -> dict:
        if not isinstance(body, dict):
            raise ApiError(422, "validation_failed", "body must be a JSON object")
        allowed = {"ecosystem", "package", "version", "day"}
        if set(body) - allowed:
            raise ApiError(422, "validation_failed", "body has unexpected fields")
        ecosystem = _ecosystem(body.get("ecosystem"))
        package = _name("package", body.get("package"))
        version = _version(body.get("version"), ecosystem)
        day = _day(body.get("day"))
        return {"ecosystem": ecosystem, "package": package,
                "version": version, "day": day}

    def _post_releases(self, caller_id, path, body, headers):
        def action(b):
            self._stale_check(b["day"])
            key = order(b["ecosystem"], b["version"])
            if (b["ecosystem"], b["package"], key) in self.releases:
                raise ApiError(409, "already_released",
                               "package and version are already released")
            self.releases[(b["ecosystem"], b["package"], key)] = {
                "ecosystem": b["ecosystem"], "package": b["package"],
                "version": b["version"], "day": b["day"],
            }
            self._rise_day(b["day"])
            return 201, {"release": {"ecosystem": b["ecosystem"], "package": b["package"],
                                     "version": b["version"], "day": b["day"]}}
        return self._with_idempotency(caller_id, path, body, headers,
                                      self._validate_release_body, action)

    # ---- advisories -----------------------------------------------------------------

    def _validate_advisory_body(self, body: Any) -> dict:
        if not isinstance(body, dict):
            raise ApiError(422, "validation_failed", "body must be a JSON object")
        allowed = {"advisory_id", "ecosystem", "package", "ranges",
                   "severity", "likelihood", "day"}
        if set(body) - allowed:
            raise ApiError(422, "validation_failed", "body has unexpected fields")
        advisory_id = _id("advisory_id", body.get("advisory_id"))
        ecosystem = _ecosystem(body.get("ecosystem"))
        package = _name("package", body.get("package"))
        ranges = _ranges(body.get("ranges"), ecosystem)
        severity = _severity(body.get("severity"))
        likelihood = _likelihood(body.get("likelihood"))
        day = _day(body.get("day"))
        return {"advisory_id": advisory_id, "ecosystem": ecosystem,
                "package": package, "ranges": ranges, "severity": severity,
                "likelihood": likelihood, "day": day}

    def _post_advisories(self, caller_id, path, body, headers):
        def action(b):
            self._stale_check(b["day"])
            if b["advisory_id"] in self.advisories:
                raise ApiError(409, "already_exists", "advisory_id is already in use")
            advisory = {
                "advisory_id": b["advisory_id"], "ecosystem": b["ecosystem"],
                "package": b["package"], "ranges": b["ranges"],
                "severity": b["severity"], "likelihood": b["likelihood"],
                "published_day": b["day"], "exploited_day": None,
            }
            self.advisories[advisory["advisory_id"]] = advisory
            self._open_at_publication(advisory)
            self._rise_day(advisory["published_day"])
            return 201, self._advisory_body(advisory)
        return self._with_idempotency(caller_id, path, body, headers,
                                      self._validate_advisory_body, action)

    def _get_advisory(self, a_id: str):
        return 200, self._advisory_body(self.advisories[a_id])

    def _validate_exploited_body(self, body: Any) -> dict:
        if not isinstance(body, dict):
            raise ApiError(422, "validation_failed", "body must be a JSON object")
        allowed = {"day"}
        if set(body) != allowed:
            raise ApiError(422, "validation_failed", "body has unexpected fields")
        return {"day": _day(body["day"])}

    def _post_exploited(self, caller_id, path, body, headers, a_id):
        def action(b):
            self._stale_check(b["day"])
            advisory = self.advisories[a_id]
            if advisory["exploited_day"] is not None:
                raise ApiError(409, "already_exploited", "advisory is already flagged")
            advisory["exploited_day"] = b["day"]
            self._rise_day(b["day"])
            return 200, self._advisory_body(advisory)
        return self._with_idempotency(caller_id, path, body, headers,
                                      self._validate_exploited_body, action)

    # ---- yanks ---------------------------------------------------------------------

    def _validate_yank_body(self, body: Any) -> dict:
        if not isinstance(body, dict):
            raise ApiError(422, "validation_failed", "body must be a JSON object")
        allowed = {"ecosystem", "package", "version", "day"}
        if set(body) - allowed:
            raise ApiError(422, "validation_failed", "body has unexpected fields")
        ecosystem = _ecosystem(body.get("ecosystem"))
        package = _name("package", body.get("package"))
        version = _version(body.get("version"), ecosystem)
        day = _day(body.get("day"))
        return {"ecosystem": ecosystem, "package": package,
                "version": version, "day": day}

    def _post_yanks(self, caller_id, path, body, headers):
        def action(b):
            self._stale_check(b["day"])
            key = order(b["ecosystem"], b["version"])
            if (b["ecosystem"], b["package"], key) not in self.releases:
                raise ApiError(409, "unknown_release",
                               "package and version are not released")
            if (b["ecosystem"], b["package"], key) in self.yanks:
                raise ApiError(409, "already_yanked", "release is already yanked")
            self.yanks[(b["ecosystem"], b["package"], key)] = {
                "ecosystem": b["ecosystem"], "package": b["package"],
                "version": b["version"], "day": b["day"],
            }
            self._rise_day(b["day"])
            return 200, {"yank": {"ecosystem": b["ecosystem"], "package": b["package"],
                                  "version": b["version"], "day": b["day"]}}
        return self._with_idempotency(caller_id, path, body, headers,
                                      self._validate_yank_body, action)

    # ---- freezes -------------------------------------------------------------------

    def _validate_freeze_body(self, body: Any) -> dict:
        if not isinstance(body, dict):
            raise ApiError(422, "validation_failed", "body must be a JSON object")
        allowed = {"deployment_id", "from", "until", "day"}
        if set(body) != allowed:
            raise ApiError(422, "validation_failed", "body has unexpected fields")
        d_id = _id("deployment_id", body.get("deployment_id"))
        from_ = _day(body.get("from"))
        until = _day(body.get("until"))
        day = _day(body.get("day"))
        if from_ < day:
            raise ApiError(422, "validation_failed", "from must be at least day")
        if until < from_:
            raise ApiError(422, "validation_failed", "until must be at least from")
        return {"deployment_id": d_id, "from": from_, "until": until, "day": day}

    def _post_freezes(self, caller_id, team_id, path, body, headers):
        def action(b):
            self._stale_check(b["day"])
            d = self.deployments.get(b["deployment_id"])
            if d is None:
                raise ApiError(404, "not_found", "unknown deployment")
            if caller_id.startswith("team:") and d["team_id"] != team_id:
                raise ApiError(404, "not_found", "unknown deployment")
            record = {"deployment_id": b["deployment_id"], "from": b["from"],
                      "until": b["until"], "day": b["day"]}
            self.freezes.setdefault(b["deployment_id"], []).append(record)
            self._rise_day(b["day"])
            return 201, {"freeze": record}
        return self._with_idempotency(caller_id, path, body, headers,
                                      self._validate_freeze_body, action)

    # ---- scans --------------------------------------------------------------------

    def _validate_scan_body(self, body: Any) -> dict:
        if not isinstance(body, dict):
            raise ApiError(422, "validation_failed", "body must be a JSON object")
        allowed = {"day", "packages"}
        if set(body) != allowed:
            raise ApiError(422, "validation_failed", "body has unexpected fields")
        day = _day(body.get("day"))
        packages_raw = body.get("packages")
        if not isinstance(packages_raw, list):
            raise ApiError(422, "validation_failed", "packages must be a list")
        seen = set()
        packages = []
        for p in packages_raw:
            if not isinstance(p, dict):
                raise ApiError(422, "validation_failed",
                               "a package must be a JSON object")
            allowed_p = {"ecosystem", "package", "version"}
            if set(p) - allowed_p:
                raise ApiError(422, "validation_failed",
                               "a package must carry exactly ecosystem, package and version")
            ecosystem = _ecosystem(p.get("ecosystem"))
            pkg = _name("package", p.get("package"))
            version = _version(p.get("version"), ecosystem)
            if (ecosystem, pkg) in seen:
                raise ApiError(422, "validation_failed", "package is listed twice")
            seen.add((ecosystem, pkg))
            packages.append({"ecosystem": ecosystem, "package": pkg, "version": version})
        # order by ecosystem name, then package name
        packages.sort(key=lambda p: (p["ecosystem"], p["package"]))
        return {"day": day, "packages": packages}

    def _post_scans(self, caller_id, path, body, headers, deployment):
        def action(b):
            self._stale_check(b["day"])
            for pkg in b["packages"]:
                key = order(pkg["ecosystem"], pkg["version"])
                if (pkg["ecosystem"], pkg["package"], key) not in self.releases:
                    raise ApiError(409, "unknown_release",
                                   "package and version are not released")
            deployment["packages"] = b["packages"]
            deployment["last_scan_day"] = b["day"]
            self._recompute_exposures(deployment["deployment_id"], b["day"])
            self._rise_day(b["day"])
            return 200, self.deployment_body(deployment)
        return self._with_idempotency(caller_id, path, body, headers,
                                      self._validate_scan_body, action)

    # ---- changes ---------------------------------------------------------------------

    def _validate_change_body(self, body: Any) -> dict:
        if not isinstance(body, dict):
            raise ApiError(422, "validation_failed", "body must be a JSON object")
        allowed = {"day", "criticality", "windows"}
        if set(body) - allowed:
            raise ApiError(422, "validation_failed", "body has unexpected fields")
        if set(body) == {"day"}:
            raise ApiError(422, "validation_failed",
                           "a change carries at least criticality or windows")
        day = _day(body.get("day"))
        out = {"day": day}
        if "criticality" in body:
            out["criticality"] = _criticality(body["criticality"])
        if "windows" in body:
            out["windows"] = _windows(body["windows"])
        return out

    def _post_changes(self, caller_id, path, body, headers, deployment):
        def action(b):
            self._stale_check(b["day"])
            if "criticality" in b:
                deployment["criticality"] = b["criticality"]
            if "windows" in b:
                deployment["windows"] = b["windows"]
            self._rise_day(b["day"])
            return 200, self.deployment_body(deployment)
        return self._with_idempotency(caller_id, path, body, headers,
                                      self._validate_change_body, action)

    # ---- deployments / exposures / summary ----------------------------------------

    def _get_deployment(self, d: dict):
        return 200, self.deployment_body(d)

    def _exposure_rows(self, caller_id: str, team_id: str | None, query: dict):
        deployment_id = None
        if "deployment_id" in query:
            raw = query["deployment_id"]
            deployment_id = raw
            d = self.deployments.get(raw)
            if d is None:
                raise ApiError(404, "not_found", "unknown deployment")
            if caller_id.startswith("team:") and d["team_id"] != team_id:
                raise ApiError(404, "not_found", "unknown deployment")
        ecosystem = None
        if "ecosystem" in query:
            raw = query["ecosystem"]
            if raw == "":
                raw = None
            else:
                if raw not in ECOSYSTEM_SET:
                    raise ApiError(422, "validation_failed",
                                   "ecosystem must be one of plain, wren, heron or crane")
                ecosystem = raw
        limit = 100
        if "limit" in query:
            raw = query["limit"]
            if not isinstance(raw, str) or not raw.isdigit() or not 1 <= int(raw) <= 500:
                raise ApiError(422, "validation_failed", "limit must be an integer from 1 to 500")
            limit = int(raw)
        after = None
        if "after" in query:
            raw = query["after"]
            parts = raw.split("/")
            if len(parts) != 2 or not all(ID_RE.match(p) for p in parts):
                raise ApiError(422, "validation_failed",
                               "after must be <deployment_id>/<advisory_id>")
            after = (parts[0], parts[1])
        rows = []
        for d_id, rec in self.exposures.items():
            d = self.deployments.get(d_id)
            if d is None:
                continue
            if caller_id.startswith("team:") and d["team_id"] != team_id:
                continue
            if deployment_id is not None and d_id != deployment_id:
                continue
            for a_id, rec_exp in rec.items():
                if ecosystem is not None and rec_exp["ecosystem"] != ecosystem:
                    continue
                rows.append((d_id, a_id, rec_exp))
        rows.sort(key=lambda r: (r[0], r[1]))
        if after is not None:
            rows = [r for r in rows if (r[0], r[1]) > after]
        out = []
        for d_id, a_id, rec_exp in rows:
            advisory = self.advisories.get(a_id)
            if advisory is None:
                continue
            out.append({
                "deployment_id": d_id, "advisory_id": a_id,
                "ecosystem": rec_exp["ecosystem"],
                "package": rec_exp["package"], "version": rec_exp["version"],
                "opened_day": rec_exp["opened_day"], "fix_by": rec_exp["fix_by"],
                "exploited": advisory["exploited_day"] is not None,
                "overdue": self.max_day > rec_exp["fix_by"],
            })
        has_more = len(out) > limit
        return out[:limit], has_more

    def _get_exposures(self, caller_id: str, team_id: str | None, query: dict):
        rows, has_more = self._exposure_rows(caller_id, team_id, query)
        return 200, {"exposures": rows, "has_more": has_more}

    def _get_summary(self):
        rows = []
        for d_id, rec in self.exposures.items():
            d = self.deployments.get(d_id)
            if d is None:
                continue
            for a_id, rec_exp in rec.items():
                advisory = self.advisories.get(a_id)
                if advisory is None:
                    continue
                rows.append({
                    "deployment_id": d_id, "advisory_id": a_id,
                    "criticality": d["criticality"], "severity": advisory["severity"],
                    "exploited_day": advisory["exploited_day"],
                    "fix_by": rec_exp["fix_by"],
                    "exploited": advisory["exploited_day"] is not None,
                    "overdue": self.max_day > rec_exp["fix_by"],
                })
        risk = sum(weight_of(r["criticality"], r["severity"], r["exploited_day"],
                             self.max_day, r["fix_by"]) for r in rows)
        return 200, {
            "day": self.max_day,
            "open_exposures": len(rows),
            "overdue": sum(1 for r in rows if r["overdue"]),
            "exploited_open": sum(1 for r in rows if r["exploited"]),
            "risk": risk,
        }

    # ---- tokens ---------------------------------------------------------------------

    def _validate_tokens_body(self, body: Any) -> dict:
        if not isinstance(body, dict):
            raise ApiError(422, "validation_failed", "body must be a JSON object")
        allowed = {"token", "day", "role", "team_id"}
        if set(body) - allowed:
            raise ApiError(422, "validation_failed", "body has unexpected fields")
        has_role = "role" in body
        has_team = "team_id" in body
        if has_role == has_team:
            raise ApiError(422, "validation_failed",
                           "body must name exactly one of role or team_id")
        if "token" not in body:
            raise ApiError(422, "validation_failed", "token is required")
        token = _token(body["token"], "token")
        if "day" not in body:
            raise ApiError(422, "validation_failed", "day is required")
        day = _day(body["day"])
        if has_role:
            role = body["role"]
            if role not in ("feed", "scanner"):
                raise ApiError(422, "validation_failed", "role must be feed or scanner")
            return {"role": role, "team_id": None, "token": token, "day": day}
        return {"role": None, "team_id": _id("team_id", body["team_id"]),
                "token": token, "day": day}

    def _post_tokens(self, caller_id, path, body, headers):
        def action(b):
            self._stale_check(b["day"])
            if b["team_id"] is not None and b["team_id"] not in self.team_ids:
                raise ApiError(404, "not_found", "unknown team")
            token = b["token"]
            held = self._all_tokens_held()
            if token in held:
                raise ApiError(409, "token_taken", "token is held or has been held")
            if token in set(self._retired_tokens):
                raise ApiError(409, "token_taken", "token is held or has been held")
            if b["role"] is not None:
                old = self.feed_token if b["role"] == "feed" else self.scanner_token
                if old:
                    self._retired_tokens.append(old)
                if b["role"] == "feed":
                    self.feed_token = token
                else:
                    self.scanner_token = token
            else:
                team = next(t for t in self.teams if t["team_id"] == b["team_id"])
                old = team["token"]
                if old:
                    self._retired_tokens.append(old)
                team["token"] = token
            self._rise_day(b["day"])
            key = "team_id" if b["team_id"] is not None else "role"
            value = b["team_id"] if b["team_id"] is not None else b["role"]
            return 200, {"token": {key: value, "day": b["day"]}}
        return self._with_idempotency(caller_id, path, body, headers,
                                      self._validate_tokens_body, action)

    # ---- plans ---------------------------------------------------------------------

    def _validate_plan_body(self, body: Any) -> dict:
        if not isinstance(body, dict):
            raise ApiError(422, "validation_failed", "body must be a JSON object")
        allowed = {"day", "slots"}
        if set(body) != allowed:
            raise ApiError(422, "validation_failed", "body has unexpected fields")
        day = _day(body.get("day"))
        slots = body.get("slots")
        if not _is_int(slots) or not 0 <= slots <= 1000:
            raise ApiError(422, "validation_failed",
                           "slots must be an integer from 0 to 1000")
        return {"day": day, "slots": slots}

    def _post_plans(self, caller_id, path, body, headers):
        def action(b):
            self._stale_check(b["day"])
            if b["day"] in self.plans:
                raise ApiError(409, "already_planned", "day is already planned")
            upgrades = self._plan_policy(b["day"], b["slots"])
            plan = {"day": b["day"], "slots": b["slots"], "upgrades": upgrades}
            self.plans[b["day"]] = plan
            self._rise_day(b["day"])
            return 201, {"plan": {"day": plan["day"], "slots": plan["slots"],
                                  "upgrades": [dict(u) for u in plan["upgrades"]]}}
        return self._with_idempotency(caller_id, path, body, headers,
                                      self._validate_plan_body, action)

    # ---- import validation ----------------------------------------------------------

    def _validate_import(self, body: Any) -> dict:
        if not isinstance(body, dict):
            raise ApiError(422, "validation_failed", "document must be a JSON object")
        if set(body) != {"export"}:
            raise ApiError(422, "validation_failed", "document has unexpected top-level fields")
        snap = body["export"]
        if not isinstance(snap, dict):
            raise ApiError(422, "validation_failed", "export must be a JSON object")

        allowed = {"teams", "deployments", "feed_token", "scanner_token", "ops_token",
                   "retired_tokens", "releases", "advisories", "exposures", "plans",
                   "yanks", "freezes", "idempotency", "max_day"}

        # tolerate a stage-1 document: release/advisory/plan records without ecosystems
        snap1_keys = {"teams", "deployments", "feed_token", "scanner_token", "ops_token",
                      "retired_tokens", "releases", "advisories", "exposures", "plans",
                      "idempotency", "max_day"}
        has_ecosystem = any(
            (isinstance(r, dict) and "ecosystem" in r)
            for r in (snap.get("releases") or []) + (snap.get("advisories") or [])
        )
        for deployment in snap.get("deployments") or []:
            for p in deployment.get("packages") or []:
                if "ecosystem" in p:
                    has_ecosystem = True
        for d, recs in (snap.get("exposures") or {}).items():
            for rec in recs:
                if "ecosystem" in rec:
                    has_ecosystem = True
        for plan in snap.get("plans") or []:
            for u in plan.get("upgrades") or []:
                if "ecosystem" in u:
                    has_ecosystem = True
        stage2_format = bool(set(snap) - snap1_keys) or has_ecosystem

        if stage2_format:
            allowed_local = allowed
        else:
            allowed_local = snap1_keys

        if set(snap) != allowed_local:
            # tolerate stage-1 documents with exactly the stage-1 keys
            if not (set(snap) == snap1_keys):
                raise ApiError(422, "validation_failed", "export has unexpected fields")
        # hmm — handled via the allowed check above; keep this defensive
        teams, team_ids, team_tokens = [], set(), set()
        if not isinstance(snap["teams"], list):
            raise ApiError(422, "validation_failed", "teams must be a list")
        for t in snap["teams"]:
            if not isinstance(t, dict) or set(t) != {"team_id", "token"}:
                raise ApiError(422, "validation_failed", "a team has unexpected fields")
            team_id = _id("team_id", t["team_id"])
            token = _token(t["token"], "token")
            if team_id in team_ids:
                raise ApiError(422, "validation_failed", "team_id is not unique")
            if token in team_tokens:
                raise ApiError(422, "validation_failed", "team tokens are not unique")
            team_ids.add(team_id)
            team_tokens.add(token)
            teams.append({"team_id": team_id, "token": token})
        feed_token = _token(snap["feed_token"], "feed_token")
        scanner_token = _token(snap["scanner_token"], "scanner_token")
        ops_token = _token(snap["ops_token"], "ops_token")
        for label, tok in (("feed_token", feed_token), ("scanner_token", scanner_token),
                          ("ops_token", ops_token)):
            if tok in team_tokens:
                raise ApiError(422, "validation_failed",
                               f"{label} collides with a team token")
        if len({feed_token, scanner_token, ops_token}) != 3:
            raise ApiError(422, "validation_failed",
                           "feed/scanner/ops tokens are not unique")
        retired = snap.get("retired_tokens", [])
        if not isinstance(retired, list):
            raise ApiError(422, "validation_failed", "retired_tokens must be a list")
        seen_retired = set()
        current_tokens = {feed_token, scanner_token, ops_token} | team_tokens
        for tok in retired:
            _token(tok, "retired_token")
            if tok in current_tokens:
                raise ApiError(422, "validation_failed", "retired token is currently held")
            if tok in seen_retired:
                raise ApiError(422, "validation_failed", "retired tokens are not unique")
            seen_retired.add(tok)
        max_day = snap["max_day"]
        if not _is_int(max_day) or max_day < 0:
            raise ApiError(422, "validation_failed",
                           "max_day must be an integer of 0 or more")

        # releases
        releases_raw = snap["releases"]
        if not isinstance(releases_raw, list):
            raise ApiError(422, "validation_failed", "releases must be a list")
        releases = {}
        for r in releases_raw:
            if not isinstance(r, dict):
                raise ApiError(422, "validation_failed", "a release has unexpected fields")
            ecosystem = r.get("ecosystem", "plain")
            if ecosystem not in ECOSYSTEM_SET:
                raise ApiError(422, "validation_failed", "ecosystem is not valid")
            allowed_r = {"package", "version", "day", "ecosystem"}
            if set(r) - allowed_r:
                raise ApiError(422, "validation_failed", "a release has unexpected fields")
            pkg = _name("package", r.get("package"))
            version = _version(r.get("version"), ecosystem)
            day = _day(r.get("day"))
            if day > max_day:
                raise ApiError(422, "validation_failed", "release day exceeds max_day")
            key = order(ecosystem, version)
            if (ecosystem, pkg, key) in releases:
                raise ApiError(422, "validation_failed", "release is not unique")
            releases[(ecosystem, pkg, key)] = {
                "ecosystem": ecosystem, "package": pkg, "version": version, "day": day,
            }

        # advisories
        advisories_raw = snap["advisories"]
        if not isinstance(advisories_raw, list):
            raise ApiError(422, "validation_failed", "advisories must be a list")
        advisories = {}
        for a in advisories_raw:
            if not isinstance(a, dict):
                raise ApiError(422, "validation_failed", "an advisory has unexpected fields")
            ecosystem = a.get("ecosystem", "plain")
            if ecosystem not in ECOSYSTEM_SET:
                raise ApiError(422, "validation_failed", "ecosystem is not valid")
            a_id = _id("advisory_id", a.get("advisory_id"))
            if a_id in advisories:
                raise ApiError(422, "validation_failed", "advisory_id is not unique")
            pkg = _name("package", a.get("package"))
            ranges = _ranges(a.get("ranges"), ecosystem)
            severity = _severity(a.get("severity"))
            likelihood = _likelihood(a.get("likelihood"))
            published = _day(a.get("published_day"))
            exploited = a.get("exploited_day")
            if exploited is not None and (not _is_int(exploited) or exploited < published):
                raise ApiError(422, "validation_failed",
                               "exploited_day must be a day of at least the published day")
            if published > max_day or (exploited is not None and exploited > max_day):
                raise ApiError(422, "validation_failed", "advisory day exceeds max_day")
            advisories[a_id] = {
                "advisory_id": a_id, "ecosystem": ecosystem, "package": pkg,
                "ranges": ranges, "severity": severity, "likelihood": likelihood,
                "published_day": published, "exploited_day": exploited,
            }

        # deployments
        deployments_raw = snap["deployments"]
        if not isinstance(deployments_raw, list):
            raise ApiError(422, "validation_failed", "deployments must be a list")
        deployments = {}
        for d in deployments_raw:
            if not isinstance(d, dict):
                raise ApiError(422, "validation_failed", "a deployment has unexpected fields")
            allowed_d = {"deployment_id", "team_id", "criticality", "windows",
                         "packages", "last_scan_day"}
            if set(d) - allowed_d:
                raise ApiError(422, "validation_failed", "a deployment has unexpected fields")
            d_id = _id("deployment_id", d.get("deployment_id"))
            team_id = _id("team_id", d.get("team_id"))
            if d_id in deployments:
                raise ApiError(422, "validation_failed", "deployment_id is not unique")
            if team_id not in team_ids:
                raise ApiError(422, "validation_failed", "deployment team_id is not a listed team")
            crit = _criticality(d.get("criticality"))
            windows = _windows(d.get("windows"))
            packages_raw = d.get("packages")
            if not isinstance(packages_raw, list):
                raise ApiError(422, "validation_failed", "packages must be a list")
            packages, seen_pkgs = [], set()
            for p in packages_raw:
                if not isinstance(p, dict):
                    raise ApiError(422, "validation_failed", "a package has unexpected fields")
                allowed_p = {"ecosystem", "package", "version"}
                if set(p) - allowed_p:
                    raise ApiError(422, "validation_failed", "a package has unexpected fields")
                ecosystem = p.get("ecosystem", "plain")
                if ecosystem not in ECOSYSTEM_SET:
                    raise ApiError(422, "validation_failed", "ecosystem is not valid")
                pkg = _name("package", p.get("package"))
                version = _version(p.get("version"), ecosystem)
                if (ecosystem, pkg) in seen_pkgs:
                    raise ApiError(422, "validation_failed", "package is listed twice")
                key = order(ecosystem, version)
                if (ecosystem, pkg, key) not in releases:
                    raise ApiError(422, "validation_failed",
                                   "a deployment runs a package and version that is not released")
                seen_pkgs.add((ecosystem, pkg))
                packages.append({"ecosystem": ecosystem, "package": pkg, "version": version})
            if packages != sorted(packages, key=lambda p: (p["ecosystem"], p["package"])):
                raise ApiError(422, "validation_failed", "packages must be in package order")
            lscan = d.get("last_scan_day")
            if lscan is not None and (not _is_int(lscan) or lscan < 0 or lscan > max_day):
                raise ApiError(422, "validation_failed",
                               "last_scan_day must be a day of at most max_day")
            deployments[d_id] = {
                "deployment_id": d_id, "team_id": team_id, "criticality": crit,
                "windows": windows, "packages": packages, "last_scan_day": lscan,
            }

        # exposures
        exposures_raw = snap.get("exposures", {})
        if not isinstance(exposures_raw, dict):
            raise ApiError(422, "validation_failed", "exposures must be an object")
        exposures = {}
        for d_id, recs in exposures_raw.items():
            if d_id not in deployments:
                raise ApiError(422, "validation_failed",
                               "exposure references an unknown deployment")
            if not isinstance(recs, list):
                raise ApiError(422, "validation_failed", "exposures must be a list")
            d = deployments[d_id]
            current = {(p["ecosystem"], p["package"]): p["version"] for p in d["packages"]}
            recs_by_a = {}
            for rec in recs:
                if not isinstance(rec, dict):
                    raise ApiError(422, "validation_failed", "an exposure has unexpected fields")
                allowed_e = {"advisory_id", "ecosystem", "package", "version",
                             "opened_day", "fix_by"}
                if set(rec) - allowed_e:
                    raise ApiError(422, "validation_failed", "an exposure has unexpected fields")
                a_id = _id("advisory_id", rec.get("advisory_id"))
                advisory = advisories.get(a_id)
                if advisory is None:
                    raise ApiError(422, "validation_failed",
                                   "exposure references an unknown advisory")
                opened = _day(rec.get("opened_day"))
                if opened > max_day:
                    raise ApiError(422, "validation_failed", "exposure day exceeds max_day")
                running = current.get((advisory["ecosystem"], advisory["package"]))
                if running is None:
                    raise ApiError(422, "validation_failed",
                                   "exposure references a package the deployment does not run")
                if not in_ranges(advisory["ecosystem"], running, advisory["ranges"]):
                    raise ApiError(422, "validation_failed", "exposure is not live")
                expected_fix_by = fix_by_for(opened, advisory["severity"])
                if rec.get("fix_by") != expected_fix_by:
                    raise ApiError(422, "validation_failed", "fix_by does not match the band")
                if rec.get("package") != advisory["package"]:
                    raise ApiError(422, "validation_failed", "exposure package mismatch")
                if rec.get("ecosystem", "plain") != advisory["ecosystem"]:
                    raise ApiError(422, "validation_failed", "exposure ecosystem mismatch")
                if rec.get("version") != running:
                    raise ApiError(422, "validation_failed", "exposure version mismatch")
                if a_id in recs_by_a:
                    raise ApiError(422, "validation_failed", "exposure is not unique")
                recs_by_a[a_id] = {
                    "ecosystem": advisory["ecosystem"], "package": advisory["package"],
                    "version": running, "opened_day": opened, "fix_by": rec["fix_by"],
                }
            exposures[d_id] = recs_by_a

        # yanks
        yanks_raw = snap.get("yanks", [])
        if not isinstance(yanks_raw, list):
            raise ApiError(422, "validation_failed", "yanks must be a list")
        yanks = {}
        for y in yanks_raw:
            if not isinstance(y, dict):
                raise ApiError(422, "validation_failed", "a yank has unexpected fields")
            allowed_y = {"ecosystem", "package", "version", "day"}
            if set(y) - allowed_y:
                raise ApiError(422, "validation_failed", "a yank has unexpected fields")
            ecosystem = y.get("ecosystem", "plain")
            if ecosystem not in ECOSYSTEM_SET:
                raise ApiError(422, "validation_failed", "ecosystem is not valid")
            pkg = _name("package", y.get("package"))
            version = _version(y.get("version"), ecosystem)
            day = _day(y.get("day"))
            if day > max_day:
                raise ApiError(422, "validation_failed", "yank day exceeds max_day")
            key = order(ecosystem, version)
            if (ecosystem, pkg, key) not in releases:
                raise ApiError(422, "validation_failed", "yank references a release that was not declared")
            if (ecosystem, pkg, key) in yanks:
                raise ApiError(422, "validation_failed", "yank is not unique")
            yanks[(ecosystem, pkg, key)] = {
                "ecosystem": ecosystem, "package": pkg, "version": version, "day": day,
            }

        # freezes
        freezes_raw = snap.get("freezes", {})
        if not isinstance(freezes_raw, dict):
            raise ApiError(422, "validation_failed", "freezes must be an object")
        freezes = {}
        for d_id, recs in freezes_raw.items():
            if d_id not in deployments:
                raise ApiError(422, "validation_failed",
                               "freeze references an unknown deployment")
            if not isinstance(recs, list):
                raise ApiError(422, "validation_failed", "freezes must be a list")
            out = []
            for f in recs:
                if not isinstance(f, dict):
                    raise ApiError(422, "validation_failed", "a freeze has unexpected fields")
                allowed_f = {"deployment_id", "from", "until", "day"}
                if set(f) - allowed_f:
                    raise ApiError(422, "validation_failed", "a freeze has unexpected fields")
                if f.get("deployment_id") != d_id:
                    raise ApiError(422, "validation_failed", "freeze names an unknown deployment")
                from_ = _day(f.get("from"))
                until = _day(f.get("until"))
                day = _day(f.get("day"))
                if from_ < day:
                    raise ApiError(422, "validation_failed", "from must be at least day")
                if until < from_:
                    raise ApiError(422, "validation_failed", "until must be at least from")
                if day > max_day:
                    raise ApiError(422, "validation_failed", "freeze day exceeds max_day")
                if until > max_day:
                    raise ApiError(422, "validation_failed", "freeze until exceeds max_day")
                out.append({"deployment_id": d_id, "from": from_, "until": until, "day": day})
            if out:
                freezes[d_id] = out

        # plans
        plans_raw = snap["plans"]
        if not isinstance(plans_raw, list):
            raise ApiError(422, "validation_failed", "plans must be a list")
        plans = {}
        for p in plans_raw:
            if not isinstance(p, dict) or set(p) != {"day", "slots", "upgrades"}:
                raise ApiError(422, "validation_failed", "a plan has unexpected fields")
            day = _day(p.get("day"))
            if day > max_day:
                raise ApiError(422, "validation_failed", "plan day exceeds max_day")
            if not _is_int(p.get("slots")) or not 0 <= p["slots"] <= 1000:
                raise ApiError(422, "validation_failed",
                               "slots must be an integer from 0 to 1000")
            if not isinstance(p["upgrades"], list):
                raise ApiError(422, "validation_failed", "upgrades must be a list")
            upgrades, pairs = [], set()
            for u in p["upgrades"]:
                if not isinstance(u, dict):
                    raise ApiError(422, "validation_failed", "an upgrade has unexpected fields")
                allowed_u = {"deployment_id", "ecosystem", "package", "version"}
                if set(u) - allowed_u:
                    raise ApiError(422, "validation_failed", "an upgrade has unexpected fields")
                d_id = _id("deployment_id", u.get("deployment_id"))
                if d_id not in deployments:
                    raise ApiError(422, "validation_failed", "upgrade references an unknown deployment")
                ecosystem = u.get("ecosystem", "plain")
                if ecosystem not in ECOSYSTEM_SET:
                    raise ApiError(422, "validation_failed", "ecosystem is not valid")
                pkg = _name("package", u.get("package"))
                version = _version(u.get("version"), ecosystem)
                if (d_id, pkg) in pairs:
                    raise ApiError(422, "validation_failed",
                                   "upgraded twice for a deployment and package")
                d = deployments[d_id]
                running = next((p2["version"] for p2 in d["packages"]
                                if p2["package"] == pkg and p2["ecosystem"] == ecosystem), None)
                key = order(ecosystem, version)
                if (ecosystem, pkg, key) not in releases:
                    raise ApiError(422, "validation_failed", "upgrade target is not released")
                if running is not None and not newer(ecosystem, version, running):
                    raise ApiError(422, "validation_failed", "upgrade target is not newer")
                if self._frozen_check(freezes, d_id, day):
                    raise ApiError(422, "validation_failed", "deployment is frozen on the plan's day")
                pairs.add((d_id, pkg))
                upgrades.append({"deployment_id": d_id, "ecosystem": ecosystem,
                                "package": pkg, "version": version})
            # the slot count may not exceed slots; rule 4 is NOT re-checked on import
            # (a stored plan must be kept as it was)
            if day in plans:
                raise ApiError(422, "validation_failed", "duplicate plan day")
            plans[day] = {"day": day, "slots": p["slots"], "upgrades": upgrades}

        # idempotency
        idem_raw = snap.get("idempotency", [])
        if not isinstance(idem_raw, list):
            raise ApiError(422, "validation_failed", "idempotency must be a list")
        idempotency = {}
        for rec in idem_raw:
            if not isinstance(rec, dict) or set(rec) != {"caller", "key", "path",
                                                        "body", "status", "response"}:
                raise ApiError(422, "validation_failed",
                               "an idempotency record has unexpected fields")
            caller = rec["caller"]
            if not isinstance(caller, str) or not (caller in {"feed", "scanner", "ops"}
                                                   or caller.startswith("team:")):
                raise ApiError(422, "validation_failed", "caller is not a valid identity")
            key = rec["key"]
            if not isinstance(key, str) or not 1 <= len(key) <= 200:
                raise ApiError(422, "validation_failed", "key is not valid")
            path = rec["path"]
            if not isinstance(path, str) or not path.startswith("/"):
                raise ApiError(422, "validation_failed", "path is not valid")
            status = rec["status"]
            if not _is_int(status) or not 200 <= status <= 599:
                raise ApiError(422, "validation_failed", "status is not valid")
            if not isinstance(rec["body"], dict):
                raise ApiError(422, "validation_failed", "body is not an object")
            if not isinstance(rec["response"], dict):
                raise ApiError(422, "validation_failed", "response is not an object")
            k = (caller, key)
            if k in idempotency:
                raise ApiError(422, "validation_failed", "idempotency record is not unique")
            idempotency[k] = {"caller": caller, "key": key, "path": path,
                             "body": json.loads(json.dumps(rec["body"])),
                             "status": status,
                             "response": json.loads(json.dumps(rec["response"]))}

        # every live exposure must be listed somewhere
        live = set()
        for d_id, d in deployments.items():
            current = {(p["ecosystem"], p["package"]): p["version"] for p in d["packages"]}
            for a_id, advisory in advisories.items():
                running = current.get((advisory["ecosystem"], advisory["package"]))
                if running is not None and in_ranges(advisory["ecosystem"], running, advisory["ranges"]):
                    live.add((d_id, a_id))
        listed = set()
        for d_id, recs in exposures.items():
            for a_id in recs:
                listed.add((d_id, a_id))
        if live != listed:
            missing = sorted(live - listed)
            extra = sorted(listed - live)
            raise ApiError(422, "validation_failed",
                           "exposures are inconsistent: "
                           f"missing {missing[:3]} extra {extra[:3]}")

        return {
            "teams": teams,
            "deployments": list(deployments.values()),
            "feed_token": feed_token, "scanner_token": scanner_token,
            "ops_token": ops_token, "retired_tokens": list(retired),
            "releases": [dict(r) for r in releases.values()],
            "advisories": list(advisories.values()),
            "exposures": exposures,
            "plans": [plans[d] for d in sorted(plans)],
            "yanks": [dict(y) for y in yanks.values()],
            "freezes": freezes,
            "idempotency": list(idempotency.values()),
            "max_day": max_day,
        }

    def _frozen_check(self, freezes: dict, d_id: str, day: int) -> bool:
        for f in freezes.get(d_id, []):
            if f["from"] <= day <= f["until"]:
                return True
        return False

