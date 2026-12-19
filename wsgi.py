"""Run Qrafted under a WSGI host (PythonAnywhere, gunicorn, ...). The app itself is server.py; this file only hands
each request to it. Set the environment in the host's WSGI file before importing this, for example:

    import os, sys
    sys.path.insert(0, "/home/<you>/qrafted")
    os.environ["QRAFTED_SECURE"] = "1"
    from wsgi import application

Reminders: the host gives no background thread, so run  python3 tools/send_reminders.py  as a scheduled task
(daily on PythonAnywhere's free plan, hourly when paid).
"""
import io
import os
import sys
from email.message import Message

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import envfile  # noqa: E402

envfile.load()  # GEMINI_API_KEY and other settings from .env next to the app
import server  # noqa: E402

server.prepare_data()  # create or bring up to date control.db and every institute's file, once per process

STATUS = {200: "OK", 201: "Created", 204: "No Content", 302: "Found", 304: "Not Modified", 400: "Bad Request",
          401: "Unauthorized", 402: "Payment Required", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
          409: "Conflict", 413: "Payload Too Large", 429: "Too Many Requests", 500: "Internal Server Error",
          502: "Bad Gateway"}


class _Request(server.Handler):
    """server.Handler driven from a WSGI environ instead of a socket: the response is collected in memory."""

    def __init__(self, environ):  # no socket: BaseHTTPRequestHandler.__init__ is not called
        self.command = environ["REQUEST_METHOD"]
        query = environ.get("QUERY_STRING", "")
        self.path = (environ.get("SCRIPT_NAME", "") + environ.get("PATH_INFO", "/")) + ("?" + query if query else "")
        self.request_version = "HTTP/1.1"
        self.requestline = f"{self.command} {self.path} HTTP/1.1"
        self.close_connection = True
        self.server = None
        self.client_address = (environ.get("REMOTE_ADDR", "127.0.0.1"), 0)
        headers = Message()
        for key, value in environ.items():
            if key.startswith("HTTP_"):
                headers[key[5:].replace("_", "-").title()] = value
        for key in ("CONTENT_TYPE", "CONTENT_LENGTH"):
            if environ.get(key):
                headers[key.replace("_", "-").title()] = environ[key]
        self.headers = headers
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = 0
        body = environ["wsgi.input"].read(length) if length > 0 else b""
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.status, self.out_headers = 500, []
        self._headers_buffer = []

    # collect the status and headers instead of writing them to a socket
    def send_response(self, code, message=None):
        self.status = code

    def send_response_only(self, code, message=None):
        self.status = code

    def send_header(self, keyword, value):
        self.out_headers.append((keyword, str(value)))

    def end_headers(self):
        pass

    def log_message(self, fmt, *args):
        pass  # the host logs each request itself


def application(environ, start_response):
    req = _Request(environ)
    method = req.command
    if method in ("GET", "HEAD"):
        req.dispatch("GET")
    elif method in ("POST", "PUT", "DELETE"):
        req.dispatch(method)
    else:
        req.send_json({"error": "Method not allowed."}, 405)
    body = req.wfile.getvalue()
    start_response(f"{req.status} {STATUS.get(req.status, 'OK')}", req.out_headers)
    return [b"" if method == "HEAD" else body]
