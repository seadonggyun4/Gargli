"""Small in-process HTTP application for the QA walkthrough."""


def application(environ, start_response):
    if environ.get("HTTP_AUTHORIZATION") == "Bearer demo":
        start_response("200 OK", [("Set-Cookie", "session=demo; HttpOnly")])
        return [b"ok"]
    start_response("401 Unauthorized", [])
    return [b"unauthorized"]
