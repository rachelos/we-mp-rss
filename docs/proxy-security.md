# Proxy security and compatibility

The image proxy now requires the existing Bearer-token or AK-SK authentication.
Clients must send credentials in the `Authorization` header; credentials in the
URL are not supported. Browser clients that previously assigned the proxy URL
directly to an `<img>` element must fetch it with authentication and display the
returned image as a blob URL instead.

## Destination restrictions

- `/tools/image/proxy` accepts public HTTP/HTTPS image URLs. It rejects non-image
  content even when the upstream server labels it as an image. Images above
  25 million pixels are rejected before cropping. Supported input formats are
  PNG, JPEG, WebP, GIF, BMP, TIFF and ICO; executable document formats such as EPS
  are not accepted.
- `/tools/image/crop` applies the same destination restrictions to `image_url`.
  Uploaded files and base64 inputs retain their existing behavior. This route
  continues not to follow redirects.
- `/proxy/{path}` retains anonymous GET, POST and OPTIONS access for the existing
  exact hostname allowlist in `apis/proxy.py`. Userinfo, other hostnames and
  non-HTTP(S) schemes are rejected. HTML/CSS rewriting remains available.

For every outgoing request, all resolved IPv4/IPv6 addresses must be public.
Resolution failures and mixed public/private answers are rejected. Connections
use a validated IP literal, while preserving the original HTTP Host and TLS
certificate hostname/SNI. Connections are not reused across requests, so two
hostnames sharing an IP cannot reuse the wrong TLS session.

Redirects are limited to five hops and each destination is validated again.
Responses are streamed with a 20 MiB decoded-body limit. Only Accept,
Accept-Language, Content-Type, User-Agent, If-None-Match and If-Modified-Since
are forwarded; credentials, cookies and client-supplied forwarding headers are
not sent upstream.

These proxy requests deliberately ignore environment proxy settings: routing
through an HTTP proxy could otherwise delegate DNS resolution outside the
validation boundary. Deployments that require a mandatory outbound proxy need
a separately reviewed egress policy; there is no unrestricted fallback.

Rejected destinations return HTTP 403, oversized responses HTTP 413, and invalid
image bodies HTTP 400. Network failures return generic errors instead of exposing
internal connection details. Authentication alone is not the SSRF protection;
destination checks remain in force for authenticated requests.

## Regression tests

With the repository's backend dependencies installed, run from the repository
root:

```bash
python -m unittest discover -s tests -p test_safe_http.py -v
python -m unittest discover -s tests -p test_proxy_security.py -v
```

The tests use controlled DNS/socket doubles and a temporary database. They cover
the reported URL forms, IPv4/IPv6 restrictions, DNS failure and rebinding,
redirects, HTTP Host/TLS SNI preservation, header filtering, response limits,
JWT/AK-SK authentication, valid images, cropping and allowed web proxy requests.
The route tests isolate unrelated export-job imports and do not contact external
services.
