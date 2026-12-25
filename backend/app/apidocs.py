"""The interactive API page.

Swagger UI comes from a CDN. The version is fixed and the browser checks each
file against its hash, so a changed file on the CDN is refused rather than run
inside a signed-in session. The page's own policy allows nothing else.
"""
import base64
import hashlib

from fastapi.responses import HTMLResponse

_BASE = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0/"
_CSS = "sha384-z/AtSaOHGn5MJ5auAHXUypohywlIWLBZo1jeGmhdpVIbCnFhxAH92cwdV41oyINc"
_JS = "sha384-fUpRgC19yPykTqzdrUbdAg8NTiu16NEKf9U12J+IJWCg8/1mEI8f2+PEIz60Wyd+"
_START = ('SwaggerUIBundle({url: "/api/openapi.json", dom_id: "#swagger-ui", '
          'deepLinking: true, validatorUrl: null});')
_START_HASH = base64.b64encode(
    hashlib.sha256(_START.encode()).digest()).decode()

CSP = "; ".join([
    "default-src 'none'",
    f"script-src {_BASE} 'sha256-{_START_HASH}'",
    f"style-src {_BASE} 'unsafe-inline'",
    "img-src 'self' data:",
    "connect-src 'self'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
])


def page(title: str) -> HTMLResponse:
    """``title`` is the app's own name, never user input."""
    return HTMLResponse(f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{title} - API</title>
<link rel="stylesheet" href="{_BASE}swagger-ui.css" integrity="{_CSS}" crossorigin="anonymous">
</head>
<body>
<div id="swagger-ui"></div>
<script src="{_BASE}swagger-ui-bundle.js" integrity="{_JS}" crossorigin="anonymous"></script>
<script>{_START}</script>
</body>
</html>
""", headers={"Content-Security-Policy": CSP})
