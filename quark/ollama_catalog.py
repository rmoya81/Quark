"""Ollama's catalog: the models it runs in its cloud and the ones that can be downloaded, beyond
the ones already on this computer, and downloads of those that the person starts themselves.

Sources, all Ollama's own:
- cloud models: https://ollama.com/api/tags, the list Ollama's docs give for its cloud
  (docs.ollama.com/cloud/models). Through a signed-in local Ollama (`ollama signin`) each runs
  under its ":cloud" name: "glm-5.3" is "glm-5.3:cloud", "gpt-oss:120b" is "gpt-oss:120b-cloud".
- downloadable models: ollama.com's model library (its search page and each model's tags
  page, with the size of every variant). Ollama has no JSON for these, so the pages are read;
  anything that can't be read is left out, never guessed.
- downloads: the local Ollama's own /api/pull, only ever started by the person.
"""

from __future__ import annotations

import html
import re
import threading
import time

SITE = "https://ollama.com"
_CACHE_SECONDS = 15 * 60
_cache: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()


class CatalogError(RuntimeError):
    pass


def _get(path: str, params: dict | None = None) -> str:
    import httpx

    key = path + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < _CACHE_SECONDS:
            return hit[1]  # type: ignore[return-value]
    try:
        response = httpx.get(SITE + path, params=params, timeout=httpx.Timeout(20), follow_redirects=True)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise CatalogError(f"ollama.com didn't answer ({exc.__class__.__name__}). Check this computer's internet connection.") from None
    with _lock:
        _cache[key] = (time.monotonic(), response.text)
    return response.text


def cloud_name(name: str) -> str:
    """The name a signed-in local Ollama runs a cloud model under."""
    family, _, tag = name.partition(":")
    return f"{family}:{tag}-cloud" if tag else f"{family}:cloud"


def _text(fragment: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment))).strip()


def _library_rows(page: str) -> list[dict]:
    """The models on one of ollama.com's search pages."""
    rows = []
    for item in re.findall(r'<li\b[^>]*>\s*<a href="/library/([^"/:]+)"(.*?)</a>\s*</li>', page, re.S):
        family, body = item
        body = re.sub(r"<svg.*?</svg>", "", body, flags=re.S)
        badges = re.findall(r'<span\s+class="inline-flex items-center rounded-md ([^"]*)"[^>]*>([^<]+)</span>', body)
        caps = [b.strip() for cls, b in badges if "indigo" in cls]
        sizes = [b.strip() for cls, b in badges if "ddf4ff" in cls or "blue-600" in cls]
        cloud = any(b.strip() == "cloud" for cls, b in badges if "cyan" in cls)
        description = re.search(r"<p[^>]*>(.*?)</p>", body, re.S)
        pulls = re.search(r'title="([\d,]+) downloads"', body)
        context = re.search(r'title="Context window">.*?<span\s*>([^<]+)</span>', body, re.S)
        updated = re.search(r'title="Updated ([^"]+)"', body)
        usage = re.search(r'title="((?:Extra high|Very high|High|Medium|Low)) usage"', body, re.I)
        rows.append({
            "family": family,
            "description": _text(description.group(1)) if description else "",
            "caps": caps,
            "sizes": sizes,
            "cloud": cloud,
            "downloads": int(pulls.group(1).replace(",", "")) if pulls else None,
            "context": context.group(1).strip() if context else None,
            "updated": updated.group(1) if updated else None,
            "usage": usage.group(1).lower() if usage else None,
        })
    return rows


def cloud_models() -> list[dict]:
    """Ollama's cloud models that can run Quark's tools, with their local (":cloud") names."""
    import json

    try:
        listed = json.loads(_get("/api/tags")).get("models", [])
    except ValueError:
        raise CatalogError("ollama.com answered something that isn't its model list.") from None
    try:
        described = {r["family"]: r for r in _library_rows(_get("/search", {"c": "cloud"}))}
    except CatalogError:
        described = {}  # the descriptions are a nicety: the list itself is enough
    models = []
    for item in listed:
        name = item.get("name") or item.get("model") or ""
        caps = item.get("capabilities") or []
        if not name or (caps and "completion" not in caps):
            continue  # classifiers and the like: they can't hold a conversation
        family = name.partition(":")[0]
        info = described.get(family, {})
        models.append({
            "id": cloud_name(name),
            "family": family,
            "variant": name.partition(":")[2],
            "tools": not caps or "tools" in caps,
            "images": "vision" in caps,
            "thinking": "thinking" in caps,
            "description": info.get("description", ""),
            "context": info.get("context"),
            "usage": info.get("usage"),  # how much it costs to use: low, medium, high
            "modified": (item.get("modified_at") or "")[:10],
        })
    # Newest first, and the ones that can't use tools (Quark can't work without) last.
    models.sort(key=lambda m: m["modified"], reverse=True)
    models.sort(key=lambda m: not m["tools"])
    return models


def library(query: str = "", page: int = 1) -> dict:
    """One page of ollama.com's models that can be downloaded (cloud-only ones left out)."""
    params: dict = {}
    if query.strip():
        params["q"] = query.strip()
    if page > 1:
        params["page"] = str(page)
    params["c"] = "tools"  # Quark can only work with models that use tools
    text = _get("/search", params)
    rows = [r for r in _library_rows(text) if r["sizes"] or not r["cloud"]]
    more = re.search(r'data-has-more="(true|false)"', text)
    return {"models": rows, "more": bool(more and more.group(1) == "true"), "page": page}


_SIZE = re.compile(r"^\d+(\.\d+)?\s*[KMGT]B(\s*-\s*\d+(\.\d+)?\s*[KMGT]B)?$")


def tags(family: str) -> list[dict]:
    """Every variant of a model, with its download size, as ollama.com lists them."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", family or ""):
        raise CatalogError("That isn't a model name.")
    text = _get(f"/library/{family}/tags")
    out: list[dict] = []
    seen = set()
    for name, body in re.findall(rf'<a href="/library/({re.escape(family)}:[^"]+)" class="md:hidden[^"]*"[^>]*>(.*?)</a>', text, re.S):
        if name in seen:
            continue
        seen.add(name)
        parts = [p.strip() for p in _text(body).split("•")]
        head = parts[0].split()
        digest = head[-1] if head else ""
        size = next((p for p in parts[1:] if _SIZE.match(p)), None)
        context = next((p.replace(" context window", "") for p in parts if p.endswith("context window")), None)
        inputs = next((p.split(" input")[0] for p in parts if " input" in p), None)
        tag = name.partition(":")[2]
        out.append({
            "id": name,
            "tag": tag,
            "size": size,
            "bytes": _bytes(size),
            "context": context,
            "images": bool(inputs and "Image" in inputs),
            "latest": "latest" in head[1:-1] if len(head) > 2 else False,
            "cloud": tag.endswith("cloud"),
            "digest": digest if re.fullmatch(r"[0-9a-f]{12}", digest) else None,
        })
    return out


def _bytes(size: str | None) -> int | None:
    if not size:
        return None
    match = re.match(r"(\d+(?:\.\d+)?)\s*([KMGT])B", size)
    if not match:
        return None
    return int(float(match.group(1)) * 1000 ** "KMGT".index(match.group(2)) * 1000)


# -- downloads (the local Ollama's /api/pull)


def api_root(base_url: str) -> str:
    root = (base_url or "").rstrip("/")
    return root[: -len("/v1")] if root.endswith("/v1") else root


class Pulls:
    """Downloads started from Settings, one per model and Ollama, followed from any screen."""

    def __init__(self) -> None:
        self.jobs: dict[tuple[str, str], dict] = {}
        self._lock = threading.Lock()

    def start(self, base_url: str, model: str, on_change=None) -> dict:
        key = (api_root(base_url), model)
        with self._lock:
            job = self.jobs.get(key)
            if job and job["state"] == "running":
                return dict(job)
            job = self.jobs[key] = {"model": model, "server": key[0], "state": "running", "status": "starting",
                                    "completed": 0, "total": 0, "error": None, "cancel": False}
        threading.Thread(target=self._run, args=(key, on_change), daemon=True, name=f"ollama-pull-{model}").start()
        return self.view(job)

    def cancel(self, base_url: str, model: str) -> bool:
        job = self.jobs.get((api_root(base_url), model))
        if not job or job["state"] != "running":
            return False
        job["cancel"] = True
        return True

    def list(self, base_url: str | None = None) -> list[dict]:
        root = api_root(base_url) if base_url else None
        return [self.view(j) for (server, _), j in list(self.jobs.items()) if root is None or server == root]

    @staticmethod
    def view(job: dict) -> dict:
        return {k: v for k, v in job.items() if k != "cancel"}

    def _run(self, key: tuple[str, str], on_change) -> None:
        import json

        import httpx

        root, model = key
        job = self.jobs[key]
        last = 0.0
        try:
            with httpx.stream("POST", f"{root}/api/pull", json={"model": model, "stream": True},
                              timeout=httpx.Timeout(60, read=600)) as response:
                if response.status_code >= 400:
                    response.read()
                    raise CatalogError(_pull_error(response.text) or f"Ollama answered {response.status_code}.")
                for line in response.iter_lines():
                    if job["cancel"]:
                        job.update(state="cancelled", status="cancelled")
                        break
                    if not line.strip():
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if event.get("error"):
                        raise CatalogError(_pull_error(line) or str(event["error"]))
                    job["status"] = event.get("status") or job["status"]
                    if event.get("total"):
                        job["total"] = int(event["total"])
                        job["completed"] = int(event.get("completed") or 0)
                    if job["status"] == "success":
                        job["state"] = "done"
                    now = time.monotonic()
                    if on_change and now - last > 0.5:
                        last = now
                        on_change(self.view(job))
            if job["state"] == "running":
                job.update(state="done" if job["status"] == "success" else "failed",
                           error=None if job["status"] == "success" else "Ollama stopped before finishing.")
        except CatalogError as exc:
            job.update(state="failed", error=str(exc))
        except httpx.HTTPError as exc:
            job.update(state="failed", error=f"Lost the connection to Ollama at {root} ({exc.__class__.__name__}).")
        if on_change:
            on_change(self.view(job))


def _pull_error(text: str) -> str | None:
    import json

    try:
        message = json.loads(text).get("error") or ""
    except (ValueError, AttributeError):
        message = text.strip()
    if not message:
        return None
    if "unauthorized" in message.lower() or "signin" in message.lower() or "sign in" in message.lower():
        return "This Ollama isn't signed in to ollama.com: run `ollama signin` on the computer Ollama runs on, then try again."
    if "file does not exist" in message or "not found" in message:
        return f"ollama.com doesn't have that model ({message})."
    return message


class SignInNeeded(CatalogError):
    def __init__(self, message: str, url: str | None) -> None:
        super().__init__(message)
        self.url = url


def ensure_cloud(base_url: str, model: str) -> None:
    """Before a cloud model is saved for a role: this Ollama has cloud models on and is signed
    in to ollama.com (else SignInNeeded, with the link Ollama gives to connect it), and knows
    the model (a pull of a few hundred bytes: the weights stay in Ollama's cloud)."""
    import httpx

    root = api_root(base_url)
    try:
        status = httpx.get(f"{root}/api/status", timeout=httpx.Timeout(10))
        if status.status_code == 200 and (status.json().get("cloud") or {}).get("disabled"):
            raise CatalogError("Cloud models are turned off in this Ollama (OLLAMA_NO_CLOUD or its settings).")
        me = httpx.post(f"{root}/api/me", timeout=httpx.Timeout(15))
        if me.status_code == 401:
            try:
                url = me.json().get("signin_url")
            except ValueError:
                url = None
            raise SignInNeeded(
                "This Ollama isn't signed in to ollama.com: run `ollama signin` on the computer Ollama runs on"
                + (", or open the link to connect it." if url else "."),
                url if isinstance(url, str) and url.startswith("https://ollama.com/") else None,
            )
        response = httpx.post(f"{root}/api/pull", json={"model": model, "stream": False}, timeout=httpx.Timeout(60))
    except httpx.HTTPError as exc:
        raise CatalogError(f"Ollama at {root} didn't answer ({exc.__class__.__name__}).") from None
    except ValueError:
        raise CatalogError(f"Ollama at {root} answered something unexpected.") from None
    if response.status_code >= 400 or '"error"' in response.text:
        raise CatalogError(_pull_error(response.text) or f"Ollama answered {response.status_code}.")


PULLS = Pulls()
