import json

from starlette.datastructures import MutableHeaders


class SpacePrefixMiddleware:
    def __init__(self, app, prefix="/__space/backend", enabled=False):
        self.app = app
        self.prefix = prefix.rstrip("/")
        self.enabled = enabled

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self.enabled:
            await self.app(scope, receive, send)
            return
        original_path = scope["path"]
        scope = dict(scope)
        scope["root_path"] = ""
        if original_path == self.prefix or original_path.startswith(self.prefix + "/"):
            scope["path"] = original_path[len(self.prefix):] or "/"
        state = {"rewrite": False, "redirect": None}

        async def prefixed_send(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(raw=message["headers"])
                location = headers.get("location")
                if location and location.startswith("/") and not location.startswith(self.prefix + "/"):
                    location = self.prefix + location
                if message["status"] in (301, 302, 303, 307, 308) and location:
                    message = {**message, "status": 200}
                    state["redirect"] = location
                    headers = MutableHeaders(raw=message["headers"])
                    del headers["location"]
                    headers["content-type"] = "text/html; charset=utf-8"
                    headers["cache-control"] = "no-store"
                    state["rewrite"] = True
                else:
                    state["rewrite"] = headers.get("content-type", "").split(";", 1)[0] in (
                        "text/html", "application/manifest+json",
                    )
                if state["rewrite"] and "content-length" in headers:
                    del headers["content-length"]
            elif message["type"] == "http.response.body":
                if state["redirect"]:
                    destination = json.dumps(state["redirect"], ensure_ascii=False)
                    body = (
                        "<!doctype html><meta charset='utf-8'>"
                        f"<script>location.replace({destination})</script>"
                        f"<a href={destination}>Продолжить</a>"
                    ).encode()
                    message = {**message, "body": body}
                elif state["rewrite"]:
                    body = message.get("body", b"")
                    for attribute in (b'href="/', b'action="/', b'src="/'):
                        body = body.replace(attribute, attribute[:-1] + self.prefix.encode() + b'/')
                    body = body.replace(b'"/static/', b'"' + self.prefix.encode() + b'/static/')
                    message = {**message, "body": body}
            await send(message)

        await self.app(scope, receive, prefixed_send)
