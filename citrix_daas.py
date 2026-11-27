import json
import platform
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# ------------------------------- USER INPUTS (edit only these) -------------------------------
CUSTOMER_ID = "your_customer_id"          # Citrix Cloud customer ID
CLIENT_ID = "your_client_id"              # Citrix API (secure) client ID
CLIENT_SECRET = "your_client_secret"      # Citrix API (secure) client secret
REGION = "US"                             # US, EU, AP-S or JP - leave as US unless Citrix onboarded you elsewhere
# ---------------------------------------------------------------------------------------------

VERIFY_SSL = True  # Citrix Cloud presents a publicly-trusted cert; only disable behind a TLS-intercepting proxy
TIMEOUT = 30
MAX_RECORDS = 50  # display trimming only - caps nested lists in the printed/kept response, see trim_lists()
DIRECTOR_AGENT_TOP = 1000
CCMETRICS_TOP = 1000
MAX_PRINT = 500_000

BASE_URLS = {
    "US": "https://api.cloud.com",
    "EU": "https://api.cloud.com",
    "AP-S": "https://api.cloud.com",
    "JP": "https://api.citrixcloud.jp",
}
AUTH_BASE_URLS = {
    "US": "https://api.cloud.com",
    "EU": "https://api.cloud.com",
    "AP-S": "https://api.cloud.com",
    "JP": "https://api.citrixcloud.jp",
}

TOKEN_ENDPOINT = "/cctrustoauth2/{customer_id}/tokens/clients"

CONNECTORS_API_ENDPOINT = "/connectors"
DIRECTOR_AGENT_API_ENDPOINT = "/monitorodata/DirectorAgent"
CCMETRICS_API_ENDPOINT = "/monitorodata/CcMetrics"

HEADERS = {"Accept": "application/json"}
SECRET_HEADERS = ("authorization",)
SUMMARY = []
CALLS = [0]


def say(line=""):
    SUMMARY.append(line)


def safe(label, fn, *args, **kwargs):
    """Run one step; on any error note it in the summary and carry on, so the script always runs to the end."""
    try:
        return fn(*args, **kwargs)
    except Exception as e:
        say("  [%s] step failed, continuing: %s: %s" % (label, type(e).__name__, e))
        return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects, so the bearer token is only ever sent to the configured host."""

    def redirect_request(self, *args, **kwargs):
        return None


def build_opener():
    ctx = ssl.create_default_context()
    if not VERIFY_SSL:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), NoRedirect())


def with_query(path, params):
    if not params:
        return path
    return path + "?" + urllib.parse.urlencode(params)


def trim_lists(obj, cap):
    """Recursively cap every list at `cap` items, regardless of which field name a given Citrix endpoint
    happens to nest its records under ('value' for DirectorAgent, a bare array for Connectors_GetAll).
    Applied right after the response is parsed, so this IS the data the script keeps and works with from
    here on - not just a display trim - and the full (capped) result can be printed as-is with nothing
    left unshown."""
    if isinstance(obj, list):
        return [trim_lists(x, cap) for x in obj[:cap]]
    if isinstance(obj, dict):
        return {k: trim_lists(v, cap) for k, v in obj.items()}
    return obj


def call(opener, url, method="GET", headers=None, body=None, raw_data=None, show_body=True):
    """Send one request, write its details to the log and return dict(status, headers, body, json, error).

    `raw_data` is already form-urlencoded bytes (used only for the token POST, which is form-urlencoded,
    not JSON). `show_body=False` is used for the token call so the live access_token is never printed,
    even though out["json"] is still parsed and returned for the caller to use.
    """
    hdrs = dict(headers or {})
    data = raw_data
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    out = {"status": None, "headers": {}, "body": "", "json": None, "error": None, "elapsed": 0.0}
    start = time.time()
    try:
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        resp = opener.open(req, timeout=TIMEOUT)
    except urllib.error.HTTPError as e:
        resp = e
    except Exception as e:
        resp = None
        out["error"] = "%s: %s" % (type(e).__name__, e)
    if resp is not None:
        try:
            out["status"] = resp.getcode()
            out["headers"] = {k.lower(): v for k, v in resp.headers.items()}
            out["body"] = resp.read(2_000_000).decode("utf-8", "replace")
            parsed = json.loads(out["body"]) if out["body"] else None
            out["json"] = trim_lists(parsed, MAX_RECORDS) if parsed is not None else None
        except json.JSONDecodeError:
            pass
        except Exception as e:
            out["error"] = "%s: %s" % (type(e).__name__, e)
    out["elapsed"] = time.time() - start
    safe("log", log_call, method, url, hdrs, body, out, show_body)
    return out


def log_call(method, url, hdrs, body, out, show_body):
    CALLS[0] += 1
    print("-" * 100)
    print("[CALL %d] %s %s" % (CALLS[0], method, url))
    shown = ["%s: %s" % (k, "<redacted>" if k.lower() in SECRET_HEADERS else v) for k, v in hdrs.items()]
    print("Request headers: %s" % ", ".join(shown))
    if body is not None:
        print("Request body: %s" % json.dumps(body))
    if out["status"] is None:
        print("Response: NO RESPONSE (%s) after %.2f s" % (out["error"], out["elapsed"]))
        return
    meta = ["HTTP %s" % out["status"], "%d characters" % len(out["body"]), "%.2f s" % out["elapsed"]]
    if out["error"]:
        meta.append("read error: %s" % out["error"])
    print("Response: %s" % " | ".join(meta))
    if not show_body:
        print("Response body: not shown")
        return
    text = json.dumps(out["json"], indent=2, ensure_ascii=False) if out["json"] is not None else out["body"]
    if len(text) > MAX_PRINT:
        text = text[:MAX_PRINT] + "\n... (truncated, %d more characters)" % (len(text) - MAX_PRINT)
    print("Response body:\n%s" % text)


def short(r):
    return "NO RESPONSE (%s)" % r["error"] if r["status"] is None else "HTTP %s" % r["status"]


def citrix_call(opener, headers, res, url, method="GET", body=None, raw_data=None, label=None, show_body=True):
    res["endpoints_total"] += 1
    r = call(opener, url, method=method, headers=headers, body=body, raw_data=raw_data, show_body=show_body)
    if r["status"] != 200:
        res["endpoints_failed"].append(label or url)
    return r


# ------------------------------------------------- auth -------------------------------------------------

def authenticate(opener, auth_base_url, customer_id, client_id, client_secret):
    """OAuth 2.0 client-credentials token exchange. Response body is never printed (show_body=False) since
    it contains the live access_token - only the HTTP status is used to judge success."""
    token_url = auth_base_url + TOKEN_ENDPOINT.format(customer_id=customer_id)
    raw = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": client_secret,
    }).encode("utf-8")
    headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
    r = call(opener, token_url, method="POST", headers=headers, raw_data=raw, show_body=False)
    say("  [Citrix DaaS] POST %s -> %s" % (TOKEN_ENDPOINT.format(customer_id=customer_id), short(r)))
    if r["status"] == 200 and isinstance(r["json"], dict) and r["json"].get("access_token"):
        return r["json"]["access_token"]
    return None


# ------------------------------------------- the 2 endpoints -------------------------------------------

def connectors_get_all(opener, headers, res, base_url):
    """Connectors_GetAll - GET {base_url}/connectors. A live snapshot - Citrix exposes no date filter for
    this endpoint, so LOOKBACK_DAYS does not apply here."""
    say("  -- Connectors_GetAll --")
    url = with_query(base_url + CONNECTORS_API_ENDPOINT, {"ExtendedData": "true"})
    r = citrix_call(opener, headers, res, url, label="Connectors_GetAll")
    count = len(r["json"]) if isinstance(r["json"], list) else 0
    say("  [Citrix DaaS] GET %s -> %s, %d connector(s) shown" % (CONNECTORS_API_ENDPOINT, short(r), count))
    return r


def director_agent(opener, headers, res, base_url):
    """DirectorAgent - GET {base_url}/monitorodata/DirectorAgent, unfiltered (current full agent/component
    inventory), paginated with $top=1000 to match the existing integration's default page size.

    No date filter is applied here on purpose: unlike Sessions/Connections, DirectorAgent is a live
    inventory whose ModifiedDate only changes when a record is updated - filtering on "modified in the
    last N days" could silently drop a connector that has been stuck down (or steadily up) with no new
    status change, which is exactly the data this is meant to catch.

    NOTE: Citrix's Monitor Service OpenAPI spec publishes no machine-readable enum anywhere for
    DirectorAgent's Component/ComponentStatus fields (confirmed: the literal string "enum" does not occur
    in the spec). This script prints the raw values as returned - mapping them to meaningful names (e.g.
    which Component integer means "Cloud Connector") requires empirical validation against this tenant's
    actual responses below, or confirmation from Citrix support.
    """
    say("  -- DirectorAgent --")
    params = {"$top": DIRECTOR_AGENT_TOP}
    url = with_query(base_url + DIRECTOR_AGENT_API_ENDPOINT, params)
    r = citrix_call(opener, headers, res, url, label="DirectorAgent")
    count = len(r["json"].get("value", [])) if isinstance(r["json"], dict) else 0
    say("  [Citrix DaaS] GET %s -> %s, %d record(s) shown" % (DIRECTOR_AGENT_API_ENDPOINT, short(r), count))
    return r


def cc_metrics(opener, headers, res, base_url):
    """CcMetrics - GET {base_url}/monitorodata/CcMetrics, unfiltered, paginated with $top=1000 to match the
    existing integration's default page size - same rationale as director_agent() above.

    Each record only carries AgentId (not a Resource Location) - cross-reference against the DirectorAgent
    response on AgentId == Id to attribute a given connector's service health to its Resource Location.
    """
    say("  -- CcMetrics --")
    params = {"$top": CCMETRICS_TOP}
    url = with_query(base_url + CCMETRICS_API_ENDPOINT, params)
    r = citrix_call(opener, headers, res, url, label="CcMetrics")
    count = len(r["json"].get("value", [])) if isinstance(r["json"], dict) else 0
    say("  [Citrix DaaS] GET %s -> %s, %d record(s) shown" % (CCMETRICS_API_ENDPOINT, short(r), count))
    return r


# ------------------------------------------------- run -------------------------------------------------

def new_result():
    return {"endpoints_total": 0, "endpoints_failed": []}


def verdict(res, authenticated):
    if not authenticated:
        return "Could not authenticate - no endpoints were queried. Check CUSTOMER_ID/CLIENT_ID/CLIENT_SECRET/REGION."
    total, failed = res["endpoints_total"], res["endpoints_failed"]
    if not failed:
        return "All %d endpoint calls returned HTTP 200." % total
    return "%d/%d endpoint calls did not return HTTP 200: %s" % (len(failed), total, ", ".join(failed))


def print_summary(res, authenticated):
    print("\n" + "=" * 100 + "\nSUMMARY\n" + "=" * 100)
    for line in SUMMARY:
        print(line)
    print("\n=== VERDICT ===")
    print(safe("verdict", verdict, res, authenticated) or "Could not work out a verdict - please send the full output.")


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    unchanged = [
        n for n, v in (("CUSTOMER_ID", CUSTOMER_ID), ("CLIENT_ID", CLIENT_ID), ("CLIENT_SECRET", CLIENT_SECRET))
        if str(v).startswith("your_")
    ]
    if unchanged:
        print("Edit the USER INPUTS at the top of the script first (still placeholder: %s)." % ", ".join(unchanged))
        return 1
    region = str(REGION).strip().upper()
    if region not in BASE_URLS:
        print("Invalid REGION %r - edit the USER INPUTS at the top of the script. Valid values: %s"
              % (REGION, ", ".join(sorted(BASE_URLS))))
        return 1

    print("Run at %s UTC, Python %s" % (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), platform.python_version()))
    print("Customer %s, region %s. API call details first, summary and verdict at the end." % (CUSTOMER_ID, region))

    base_url = BASE_URLS[region]
    auth_base_url = AUTH_BASE_URLS[region]

    opener = build_opener()
    res = new_result()

    say("=== Authentication ===")
    access_token = safe("authenticate", authenticate, opener, auth_base_url, CUSTOMER_ID, CLIENT_ID, CLIENT_SECRET)
    if not access_token:
        say("  [Citrix DaaS] authentication failed - no further calls will be made")
        safe("summary", print_summary, res, False)
        return 1

    headers = dict(HEADERS)
    headers["Authorization"] = "CWSAuth Bearer=%s" % access_token
    headers["Citrix-CustomerId"] = CUSTOMER_ID

    say("\n=== Cloud Connectors / Resource Locations ===")
    safe("Connectors_GetAll", connectors_get_all, opener, headers, res, base_url)
    safe("DirectorAgent", director_agent, opener, headers, res, base_url)
    safe("CcMetrics", cc_metrics, opener, headers, res, base_url)

    safe("summary", print_summary, res, True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print("Unexpected error, please send this output: %s: %s" % (type(e).__name__, e))
        sys.exit(1)
