"""Exact-path access to the optional production workstation build."""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from starlette.responses import Response

SHELL = frozenset(
    {
        "/",
        "/workstation",
        "/cases",
        "/validation",
        "/registry",
        "/operations",
        "/telemetry",
        "/incidents",
        "/evaluation",
        "/experiments",
    }
)
ASSET = re.compile(r"[A-Za-z0-9_-]+-[A-Za-z0-9_-]{8,}\.(?:js|css|woff2|svg)")
MIME = {
    ".js": "text/javascript",
    ".css": "text/css",
    ".woff2": "font/woff2",
    ".svg": "image/svg+xml",
}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; "
    "font-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'none'; object-src 'none'"
)
ASSET_PREFIX = "/workstation-assets/"
PRESENTATION_PREFIX = "/presentation-assets/"
PUBLIC_FILES = {
    "favicon.svg",
    "wordmark.svg",
    "wordmark-dark.svg",
    "plex-400.woff2",
    "plex-600.woff2",
    "plex-mono.woff2",
    "plex-sans-license.txt",
    "plex-mono-license.txt",
    "product.css",
    "theme.mjs",
    "demo.mjs",
    "recording.mjs",
    *(
        f"{mode}-{theme}.png"
        for mode in ("workstation", "cases", "validation", "registry")
        for theme in ("alabaster", "control-room")
    ),
}
PRESENTATION_MIME = {**MIME, ".mjs": "text/javascript", ".png": "image/png", ".txt": "text/plain"}


@dataclass(frozen=True)
class Workstation:
    shell: bytes
    assets: dict[str, tuple[bytes, str]]
    presentation: dict[str, tuple[bytes, str]] = field(default_factory=dict)

    @classmethod
    def load(cls, folder: Path | None = None) -> "Workstation | None":
        root = folder if folder is not None else Path(__file__).parent.parent / "workstation_dist"
        if not root.exists():
            return None
        if root.is_symlink() or root.is_junction():
            raise ValueError("workstation build directory cannot be a link")
        manifest = _read(root / "manifest.json", 8192)
        names = json.loads(manifest)
        if (
            not isinstance(names, list)
            or not 1 <= len(names) <= 64
            or any(not isinstance(name, str) or not ASSET.fullmatch(name) for name in names)
            or len(set(names)) != len(names)
        ):
            raise ValueError("invalid workstation asset inventory")
        assets = {}
        total_bytes = 0
        directory = root / "assets"
        if directory.is_symlink() or directory.is_junction():
            raise ValueError("workstation assets directory cannot be a link")
        for name in names:
            path = directory / name
            data = _read(path, 2 * 1024**2)
            total_bytes += len(data)
            if total_bytes > 4 * 1024**2:
                raise ValueError("workstation asset budget exceeded")
            assets[ASSET_PREFIX + name] = (data, MIME[path.suffix])
        return cls(_read(root / "index.html", 32 * 1024), assets, _presentation(root))

    def public(self, path: str) -> bool:
        return path in SHELL or path in self.assets or path in self.presentation

    def serve(self, path: str, method: str) -> Response:
        if path in self.presentation:
            body, mime = self.presentation[path]
            cache = "no-store" if mime == "text/html" else "public, no-cache"
            policy = CSP.replace("connect-src 'self'", "connect-src 'none'")
        elif path in SHELL:
            body, mime, cache = self.shell, "text/html", "no-store"
            policy = CSP
        else:
            body, mime = self.assets[path]
            cache = "public, max-age=31536000, immutable"
            policy = CSP
        return Response(
            b"" if method == "HEAD" else body,
            media_type=mime,
            headers={
                "Content-Security-Policy": policy,
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "Cross-Origin-Resource-Policy": "same-origin",
                "Cache-Control": cache,
                "Content-Length": str(len(body)),
            },
        )


def _presentation(root: Path) -> dict[str, tuple[bytes, str]]:
    product = root / "presentation"
    if not product.exists():
        return {}
    assets = product / "presentation-assets"
    demo = product / "demo"
    if any(path.is_symlink() or path.is_junction() for path in (product, demo, assets)):
        raise ValueError("presentation build directory cannot be a link")
    if {path.name for path in assets.iterdir()} != PUBLIC_FILES:
        raise ValueError("unexpected presentation asset inventory")
    result = {}
    size = 0
    for name in PUBLIC_FILES:
        path = assets / name
        data = _read(path, 512 * 1024)
        size += len(data)
        if size > 3 * 1024**2:
            raise ValueError("presentation asset budget exceeded")
        result[PRESENTATION_PREFIX + name] = data, PRESENTATION_MIME[path.suffix]
    result["/"] = _read(product / "index.html", 32 * 1024), "text/html"
    result["/demo/"] = result["/demo"] = _read(demo / "index.html", 32 * 1024), "text/html"
    return result


def _read(path: Path, limit: int) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError("workstation build is incomplete or contains a link")
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("workstation asset exceeds size limit")
    return data
