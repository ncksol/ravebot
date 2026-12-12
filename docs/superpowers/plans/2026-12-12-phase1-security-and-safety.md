# Phase 1 Security and Safety Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deploy the intended `main` commit, keep Teamup credentials out of bot logs, and make commands, announcement status and event rendering safe without taking public group features away.

**Architecture:** One focused PR (approach A). Separate deploy eligibility from the production lock. Keep existing modules: filter incoming Telegram updates at registration and handler entry, scope status to PTB chat data, validate external JSON at ingestion, and escape text only at HTML rendering boundaries.

**Tech Stack:** Python 3.11, python-telegram-bot 20.6, PicklePersistence, requests, python-dateutil, stdlib `html` and `logging`, pytest/pytest-asyncio, GitHub Actions, Docker/ACR, Azure Container Apps.

**Spec:** docs/superpowers/specs/2026-12-12-phase1-security-and-safety-design.md

## Global Constraints

- Python 3.11 (`apps/bot/Dockerfile` uses `python:3.11-slim`; CI uses `python-version: '3.11'`).
- `python-telegram-bot[job-queue]==20.6` (`apps/bot/requirements.txt`).
- CI from `apps/bot`: `flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics` (hard fail); `flake8 . --count --exit-zero --max-complexity=10 --max-line-length=127 --statistics` (warnings only); `black --check --diff .` (default 88-char line length); `pytest -v --tb=short` with the dummy env from `test.yml`.
- Do not add dependencies.
- Do **not** add admin checks, allowlists or group allowlists to `/createevent`, `/update`, `/rave`, `/calendar` or `/help` in group chats. In private chats ignore commands unless they come from `ADMIN_ID`.
- Do **not** break production when the `ANNOUNCEMENT_CHAT_ID` repository variable is unset. Production relies on the `-1001897698612` fallback in `azure-deploy.yml`; interval and first-run defaults remain `'3600'` and `'60'`.
- Do **not** break loading of the existing `bot_data` pickle. No new pickled classes, no changes to the attribute set of `Event` or `Cache`.
- Do not change the user-facing Russian strings in `text.py`. Ignored commands are ignored silently, so no new text is needed.

## Review Focus

1. A rerun that acquires the lock after `main` has moved must skip **all** publication; an unreadable tip is an error, not permission to deploy (T1).
2. A longer calendar key containing the API key must be masked in full, even inside a date parser error (T2).
3. A missing/null `events` envelope must retain the previous week cache; a valid empty list must clear it (T3).
4. An old private duplicate button or an inline callback with no message must be acknowledged without consuming the pending event, sending a reply, or editing anything (T6).
5. From an admin DM, a configured chat with absent or non-mapping state must never borrow the DM's cache, message ID, or status, even with a legacy record (T7).

---

## File Structure

| File(s) | Responsibility |
|---|---|
| `docs/superpowers/specs/2026-12-12-phase1-security-and-safety-design.md` and `docs/superpowers/plans/2026-12-12-phase1-security-and-safety.md` | Create together, first commit: approved design and this execution plan. |
| `.github/workflows/azure-deploy.yml` | Eligibility, immutable target, lock, stale check, promotion/release order. |
| `apps/bot/events_calendar.py` / `apps/bot/tests/test_events_calendar.py` | Teamup diagnostics, envelope/item parsing, searchable IDs and outgoing payloads. |
| `apps/bot/ra.py` / `apps/bot/tests/test_ra.py` | GraphQL envelope, typed event fields and date failures. |
| `apps/bot/main.py` / `apps/bot/tests/test_main.py` | Guard, registration/callbacks, status isolation, HTML status and `/kick`; reuse cache regressions. |
| `apps/bot/models.py` / `apps/bot/tests/test_models.py` | HTML event rendering and compatibility with legacy stored instances. |
| `apps/bot/utils.py` / `apps/bot/tests/test_utils.py` | Null-safe truncation, mention rendering, single INFO output. |

Anchors below are **pre-change** lines of `main` at `9697bb945b67b86b1d4a1fdcf7d82bcc27161cb0`. Use the symbols after lines shift. `.github/workflows/test.yml:25-48,58-85`, `apps/bot/settings.py:18-56`, `apps/bot/requirements.txt:1-8` and `text.py` are references, not edits. No Dice, onboarding-state, rate-limiter, duplicate-ownership, ban/unban, infrastructure/secrets or dependency work.

**Command convention:** PowerShell; run bot tests/checks from `apps\bot` with the environment in T10 already set. All test inputs are synthetic; use local mocks, not Telegram/Teamup/RA/Azure. Test snippets specify names, inputs and assertions; use the existing test classes and `MagicMock`/`AsyncMock` arrangements. After each Python task's focused green command, run `black --check --diff .` and `flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics` there. For each commit stage **only** the changes listed for that task and use `git commit -m "<message>" -m "Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>"`. T0 is documentation; T10 is verification, not an empty commit.

### Task 0: Put the approved decision and plan in the PR

**Files:** Create `docs/superpowers/specs/2026-12-12-phase1-security-and-safety-design.md` and `docs/superpowers/plans/2026-12-12-phase1-security-and-safety.md`.

**Interfaces:**
- Consumes: the approved `2026-12-12-phase1-security-and-safety-design.md` and `2026-12-12-phase1-security-and-safety-plan.md` in the coordinator's session `files` directory.
- Produces: the two versioned Markdown paths above; no runtime interface.

- [ ] **Step 1: Define the check.** From repo root set `$src` to the directory containing the two handed-off artifacts, `$design = '2026-12-12-phase1-security-and-safety-design.md'`, `$plan = '2026-12-12-phase1-security-and-safety-plan.md'`, `$d = "docs\superpowers\specs\$design"` and `$p = 'docs\superpowers\plans\2026-12-12-phase1-security-and-safety.md'`.
- [ ] **Step 2: Check red.** `(Test-Path $d) -and (Test-Path $p)` is `False` on the baseline.
- [ ] **Step 3: Copy** both approved artifacts unchanged to their respective destinations; do not copy any session logs or credentials.
- [ ] **Step 4: Check green.** `((Get-FileHash "$src\$design").Hash -eq (Get-FileHash $d).Hash) -and ((Get-FileHash "$src\$plan").Hash -eq (Get-FileHash $p).Hash)` must be `True` before staging.
- [ ] **Step 5: Commit** `docs: record phase one security and safety design and plan`.

### Task 1: Resolve one deploy target and promote only after Azure accepts it

**Files:** Modify `.github/workflows/azure-deploy.yml:3-139`; reference `.github/workflows/test.yml:1-11`. The offline workflow contract below travels with the plan; no new CI tooling or package.

**Interfaces:**
- Consumes: `workflow_run.{conclusion,event,head_branch,head_repository.full_name,head_sha}` or dispatch `GITHUB_REF`/`GITHUB_SHA`; `steps.version.outputs.version: str`; `secrets.ACR_USERNAME`/`secrets.ACR_PASSWORD` for the registry API probe in `id: image`.
- Produces: `jobs.resolve.outputs.sha: str` (40 lowercase hex), `deploy.env.TARGET_SHA: str`, `steps.current.outputs.deploy: "true" | "false"`, `steps.pre_deploy_current.outputs.deploy: "true" | "false"`, `steps.version.outputs.{version: str, create_release: "true" | "false"}`, `steps.image.outputs.{build: str, ref: str, reused: "true" | "false"}` (image to promote; deployed digest or run-unique tag; whether the commit's existing `:${TARGET_SHA}` image was reused), SHA image tag and release tag **pointing to** that SHA.

- [ ] **Step 1: Define the failing workflow contract.** From repo root assign this here-string to `$deployChecks`. Use a host Python with an **already available** YAML parser (PyYAML is present on the authoring host) and Git Bash with its `openssl` on PATH, independent of the bot venv. No dispatch, Azure login, or network call beyond the loopback registry, also used as an https proxy, that the contract starts. This tests the actual shell fragments, not a second implementation of their decisions:

```powershell
$deployChecks = @'
from pathlib import Path
import base64, http.server, json, os, re, socket, ssl, subprocess, tempfile, threading, urllib.parse, yaml
w = yaml.load(Path(".github/workflows/azure-deploy.yml").read_text(), Loader=yaml.BaseLoader)
j = w["jobs"]
r, d = j["resolve"], j["deploy"]
steps = d["steps"]
by_id = {s["id"]: s for s in steps if "id" in s}
scripts = [s.get("run","") for s in steps]
a, b, t = "a"*40, "b"*40, "c"*40
CURRENT = "steps.current.outputs.deploy == 'true'"
BOTH = CURRENT + " && steps.pre_deploy_current.outputs.deploy == 'true'"
def gate(s): return " ".join(s.get("if","").split())
def test_eligibility_and_lock():
    assert gate(r) == ("github.event_name == 'workflow_dispatch' || "
        "(github.event_name == 'workflow_run' && github.event.workflow_run.conclusion == 'success' && "
        "github.event.workflow_run.event == 'push' && github.event.workflow_run.head_branch == 'main' && "
        "github.event.workflow_run.head_repository.full_name == github.repository)")
    assert "concurrency" not in w and "concurrency" not in r and "secrets." not in str(r)
    assert d["needs"] == "resolve" and d["concurrency"] == {
        "group":"azure-deploy-prod","cancel-in-progress":"false","queue":"max"}
    assert "permissions" not in w and r["permissions"] == {} and d["permissions"] == {"contents":"write"}
    assert r["outputs"]["sha"] == "${{ steps.target.outputs.sha }}"
    assert r["steps"][0]["env"]["RUN_HEAD_SHA"] == "${{ github.event.workflow_run.head_sha }}"
    assert d["env"]["TARGET_SHA"] == steps[0]["with"]["ref"] == "${{ needs.resolve.outputs.sha }}"
def run_shell(script, **env):
    with tempfile.TemporaryDirectory() as td:
        p = subprocess.run(["bash","-eu","-o","pipefail","-c",script], cwd=td,
            env={**os.environ, **env, "GITHUB_OUTPUT":"result"}, capture_output=True, text=True)
        out = Path(td,"result")
        return p.returncode, out.read_text().strip() if out.exists() else "", p.stdout + p.stderr
def shell(script, **env):
    return run_shell(script, **env)[:2]
def test_target_resolution():
    script = r["steps"][0]["run"]
    def run(kind, ref, head):
        return shell(script, GITHUB_EVENT_NAME=kind, GITHUB_REF=ref, GITHUB_SHA=b, RUN_HEAD_SHA=head)
    assert run("workflow_run","refs/heads/main",a) == (0,"sha="+a)
    assert run("workflow_dispatch","refs/heads/main",a) == (0,"sha="+b)
    for ref in ("refs/heads/develop","refs/heads/Main","refs/tags/main"):
        assert run("workflow_dispatch",ref,a)[0] != 0
    assert run("workflow_run","refs/heads/main","not-a-sha")[0] != 0
def test_stale_target_cannot_ship():
    assert steps[0]["uses"] == "actions/checkout@v4" and steps[1]["id"] == "current"
    fake_git = 'git() { if [ -n "$TIP" ]; then printf "%s\\trefs/heads/main\\n" "$TIP"; fi; }\n'
    for step in (by_id["current"], by_id["pre_deploy_current"]):
        script = step["run"]
        assert "git ls-remote origin refs/heads/main" in script
        assert shell(fake_git+script,TARGET_SHA=a,TIP=a) == (0,"deploy=true")
        assert shell(fake_git+script,TARGET_SHA=a,TIP=b) == (0,"deploy=false")
        assert shell(fake_git+script,TARGET_SHA=a,TIP="")[0] != 0
    assert not re.search(r"github\.sha|GITHUB_SHA", str(d), re.I)
    build, = [i for i,s in enumerate(scripts) if "docker build" in s]
    recheck = steps.index(by_id["pre_deploy_current"])
    ship, = [i for i,s in enumerate(scripts) if "az containerapp update" in s]
    promote, = [i for i,s in enumerate(scripts) if re.search(r"docker push[^\n]*:latest",s)]
    release, = [i for i,s in enumerate(scripts) if "gh release create" in s]
    assert build < recheck == ship - 1 and ship < promote < release == len(steps) - 1
    assert all(gate(s) == CURRENT for s in steps[2:ship])
    assert gate(steps[ship]) == gate(steps[promote]) == BOTH
    assert gate(steps[release]) == BOTH + " && steps.version.outputs.create_release == 'true'"
annotated = lambda tag, sha: f"{t}\trefs/tags/{tag}\n{sha}\trefs/tags/{tag}^{{}}\n"
light = lambda tag, sha: f"{sha}\trefs/tags/{tag}\n"
LS_REMOTE = ('ls-remote) [ -z "${GIT_FAIL:-}" ] || return 2; shift 3; local p; '
    'for p in "$@"; do printf "%s" "$REFS" | awk -v r="$p" \'$2 == r\'; done ;; ')
fake_docker = ('docker() { case "$1" in inspect) case "$2" in *RepoDigests*) [ -n "$DIGEST" ] && printf "%s\\n" "$DIGEST" ;; '
    '*) printf "PATH=/usr/bin\\n%s\\n" "${IMAGE_ENV:-}" ;; esac ;; '
    '*) printf "docker %s\\n" "$*" >> "$GITHUB_OUTPUT"; case "$1" in '
    'build) [ -z "${BUILD_FAIL:-}" ] ;; pull) [ -z "${PULL_FAIL:-}" ] ;; esac ;; esac; }\n')
USER, PASSWORD, WRONG, TOKEN = "probe-user-7f3a", "probe-pass-9c1e", "probe-wrong-5e0d", "probe-token-4b2d"
BASIC, WRONG_BASIC = ("Basic " + base64.b64encode(f"{USER}:{p}".encode()).decode() for p in (PASSWORD, WRONG))
SECRETS = (USER, PASSWORD, WRONG, TOKEN, BASIC[6:], WRONG_BASIC[6:])
MEDIA = {"application/vnd.docker.distribution.manifest.v2+json", "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json", "application/vnd.oci.image.manifest.v1+json"}
CERT_CONFIG = (b"[req]\ndistinguished_name = dn\nx509_extensions = ext\nprompt = no\n[dn]\nCN = localhost\n"
    b"[ext]\nbasicConstraints = critical,CA:TRUE\nkeyUsage = critical,digitalSignature,keyCertSign\n"
    b"subjectKeyIdentifier = hash\nauthorityKeyIdentifier = keyid:always\nsubjectAltName = DNS:localhost,DNS:acr.test,IP:127.0.0.1\n")
PLAN, SEEN = {}, []
class Registry(http.server.BaseHTTPRequestHandler):
    def do_CONNECT(self):  # as an https proxy: record the target, then serve the tunnel as the registry
        SEEN.append((self.server.server_address[1], "CONNECT " + self.path, "", ""))
        self.send_response(200); self.end_headers(); self.close_connection = True
        Registry(self.server.tls.wrap_socket(self.connection, server_side=True), self.client_address, self.server)
    def do_GET(self):
        auth, path = self.headers.get("Authorization", ""), self.path
        SEEN.append((self.server.server_address[1], path, auth, self.headers.get("Accept", "")))
        if path.startswith("/v2/"):
            key = {"Bearer " + TOKEN: "bearer", BASIC: "first"}.get(auth, "unauth")
        else:
            key = ("token" if auth == BASIC else "denied") if path.startswith("/oauth2/token") else "other"
        status, headers, body = PLAN[key]
        self.send_response(status)
        for name, value in {**headers, "Content-Length": str(len(body))}.items():
            self.send_header(name, value)
        self.end_headers(); self.wfile.write(body)
    def log_message(self, *args): pass
def serve(tls):
    class Server(http.server.ThreadingHTTPServer):
        def handle_error(self, *args): pass
        def get_request(self):  # TLS and plain HTTP share the port, so a plain request is seen too
            sock, addr = self.socket.accept(); sock.settimeout(10)
            if sock.recv(1, socket.MSG_PEEK) == b"\x16":
                sock = tls.wrap_socket(sock, server_side=True)
            return sock, addr
    server = Server(("127.0.0.1", 0), Registry); server.tls = tls
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
def test_immutable_image_ships_before_tags():
    image = by_id["image"]
    assert "docker" not in "\n".join(scripts[:steps.index(image)])
    assert gate(image) == CURRENT and "docker inspect --format='{{index .RepoDigests 0}}'" in image["run"]
    assert image["env"]["ACR_USERNAME"] == "${{ secrets.ACR_USERNAME }}"
    assert image["env"]["ACR_PASSWORD"] == "${{ secrets.ACR_PASSWORD }}"
    assert "create_release" not in str(image).lower()
    with tempfile.TemporaryDirectory() as td:
        Path(td, "req.cnf").write_bytes(CERT_CONFIG)
        subprocess.run(["bash", "-c", "openssl req -x509 -newkey rsa:2048 -nodes -days 1 -config req.cnf "
            "-keyout key.pem -out cert.pem"], cwd=td, check=True, capture_output=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(str(Path(td, "cert.pem")), str(Path(td, "key.pem")))
        servers = [serve(tls), serve(tls)]
        try:
            check_registry_probe(image, *(s.server_address[1] for s in servers), str(Path(td, "cert.pem")))
        finally:
            for s in servers:
                s.shutdown(); s.server_close()
    tag, sha_tag, latest = f"acr.test/bot:build-{a}-9-2", f"acr.test/bot:{a}", "acr.test/bot:latest"
    ship = steps[ship_index()]
    assert ship["env"]["IMAGE_REF"] == "${{ steps.image.outputs.ref }}" and '--image "${IMAGE_REF}"' in ship["run"]
    assert ship["env"]["ANNOUNCEMENT_CHAT_ID"] == "${{ vars.ANNOUNCEMENT_CHAT_ID || '-1001897698612' }}"
    promote = steps[ship_index() + 1]
    assert promote["env"]["BUILD_IMAGE"] == "${{ steps.image.outputs.build }}"
    assert promote["env"]["REUSED"] == "${{ steps.image.outputs.reused }}"
    def promote_run(build, reused):
        return shell(fake_docker+promote["run"], BUILD_IMAGE=build, REUSED=reused, DIGEST="",
            ACR_REGISTRY="acr.test", IMAGE_NAME="bot", TARGET_SHA=a)
    assert promote_run(tag, "false") == (0, f"docker tag {tag} {sha_tag}\ndocker push {sha_tag}\n"
        f"docker tag {tag} {latest}\ndocker push {latest}")
    assert promote_run(sha_tag, "true") == (0, f"docker tag {sha_tag} {latest}\ndocker push {latest}")
def check_registry_probe(image, port, other_port, cert):
    reg = f"127.0.0.1:{port}"
    tag, sha_tag, manifest_path = f"{reg}/bot:build-{a}-9-2", f"{reg}/bot:{a}", f"/v2/bot/manifests/{a}"
    digest, foreign = f"{reg}/bot@sha256:" + "d"*64, "other.test/bot@sha256:" + "d"*64
    built = f"docker build --build-arg APP_VERSION=v1.0.4 -t {tag} ./apps/bot\ndocker push {tag}\n"
    pulled, baked = f"docker pull {sha_tag}\n", "APP_VERSION=v1.0.4"
    reused = pulled + f"build={sha_tag}\nref={digest}\nreused=true"
    rebuilt = built + f"build={tag}\nref={digest}\nreused=false"
    def code(*codes):
        return json.dumps({"errors": [{"code": c, "message": "m"} for c in codes]}).encode()
    def challenge(realm, scheme="Bearer"):
        params = f'realm="{realm}",service="{reg}",scope="repository:bot:pull"'
        return 401, {"WWW-Authenticate": f"{scheme} {params}"}, code("UNAUTHORIZED")
    bearer = challenge(f"https://{reg}/oauth2/token")
    manifest = (200, {"Content-Type": "application/vnd.oci.image.index.v1+json"}, b'{"schemaVersion":2}')
    granted = (200, {}, json.dumps({"access_token": TOKEN}).encode())
    absent = (404, {}, code("MANIFEST_UNKNOWN"))
    def run(first, then=(500, {}, b""), token=granted, unauth=(401, {}, code("UNAUTHORIZED")), out=digest, env=baked,
            prefix="", **extra):
        PLAN.clear(); SEEN.clear()
        PLAN.update(first=first, bearer=then, unauth=unauth, token=token, denied=(401, {}, code("UNAUTHORIZED")),
            other=manifest)
        rc, result, logs = run_shell(prefix + fake_docker + image["run"], **{"ACR_REGISTRY": reg,
            "IMAGE_NAME": "bot", "TARGET_SHA": a, "ACR_USERNAME": USER, "ACR_PASSWORD": PASSWORD,
            "SSL_CERT_FILE": cert, "no_proxy": "*", "NO_PROXY": "*", "DIGEST": out, "IMAGE_ENV": env,
            "GITHUB_RUN_ID": "9", "GITHUB_RUN_ATTEMPT": "2", "APP_VERSION": "v1.0.4", **extra})
        assert not any(s in result + logs for s in SECRETS)
        return rc, result
    def fails(result, logged=""):
        return result[0] != 0 and result[1] == logged.strip()
    def requests():
        return [(path, auth) for _, path, auth, _ in SEEN]
    # The tag exists: 200, directly or after the bearer token exchange with the registry's own realm.
    assert run(bearer, then=manifest) == (0, reused)
    token_url = urllib.parse.urlsplit(SEEN[1][1])
    assert requests() == [(manifest_path, BASIC), (SEEN[1][1], BASIC), (manifest_path, "Bearer " + TOKEN)]
    assert {SEEN[1][0], token_url.path} == {port, "/oauth2/token"} and urllib.parse.parse_qs(token_url.query) == {
        "service": [reg], "scope": ["repository:bot:pull"]}
    assert all({m.strip() for m in accept.split(",")} == MEDIA for _, p, _, accept in SEEN if p == manifest_path)
    assert run(bearer, then=manifest, token=(200, {}, json.dumps({"token": TOKEN}).encode())) == (0, reused)
    assert run(manifest) == (0, reused) and requests() == [(manifest_path, BASIC)]
    # Only an authenticated answer counts: a 404 to an anonymous request never triggers a build.
    assert run(manifest, unauth=absent) == (0, reused) and run(bearer, then=manifest, unauth=absent) == (0, reused)
    for env in ("APP_VERSION=v1.0.3", "APP_VERSION=v1.0.40", "APP_VERSION=v1x0x4", "XAPP_VERSION=v1.0.4", ""):
        assert fails(run(manifest, env=env), pulled)
    assert fails(run(manifest, PULL_FAIL="1"), pulled)
    for other in ("", foreign):
        assert fails(run(manifest, out=other), pulled)
    # Confirmed absent: a 404 whose JSON errors all name the manifest or the repository as unknown.
    for body in (code("MANIFEST_UNKNOWN"), code("NAME_UNKNOWN"), code("NAME_UNKNOWN", "MANIFEST_UNKNOWN")):
        assert run((404, {}, body)) == (0, rebuilt) and run(bearer, then=(404, {}, body)) == (0, rebuilt)
    for other in ("", foreign):
        assert run((404, {}, code("NAME_UNKNOWN")), out=other) == (0, built + f"build={tag}\nref={tag}\nreused=false")
    assert fails(run(absent, BUILD_FAIL="1"), built.splitlines()[0])
    # Anything else stops the run before docker runs, and never prints a credential or token.
    unproven = [(404, {}, body) for body in (b"<html>404 Not Found</html>", code("BLOB_UNKNOWN"), b'{"errors":[]}',
        b'{"errors":{"code":"MANIFEST_UNKNOWN"}}', b'{"errors":["MANIFEST_UNKNOWN"]}', b'["MANIFEST_UNKNOWN"]',
        code("manifest_unknown"), b"MANIFEST_UNKNOWN", b"", code("MANIFEST_UNKNOWN", "DENIED"),
        code("UNAUTHORIZED", "NAME_UNKNOWN"), code("BLOB_UNKNOWN", "MANIFEST_UNKNOWN"),
        b'{"errors":[{"code":"MANIFEST_UNKNOWN"},"DENIED"]}', b'{"errors":[{"code":"MANIFEST_UNKNOWN"},{}]}')]
    unproven += [(status, {}, code("MANIFEST_UNKNOWN")) for status in (400, 401, 403, 410, 429, 500, 503)]
    for answer in unproven:
        assert fails(run(answer)) and fails(run(bearer, then=answer))
    moved = (302, {"Location": f"https://localhost:{port}/moved"}, b"")
    for args in ((moved,), (bearer, moved)):
        assert fails(run(*args)) and all(p != "/moved" for p, _ in requests())
    for token in ((503, {}, b""), (200, {}, b"not json"), (200, {}, b'{"token":""}'), (200, {}, b"[]")):
        assert fails(run(bearer, then=manifest, token=token))
    assert fails(run(manifest, then=manifest, unauth=bearer, ACR_PASSWORD=WRONG))
    assert requests() == [(manifest_path, WRONG_BASIC), (SEEN[1][1], WRONG_BASIC)]
    for missing in ("ACR_USERNAME", "ACR_PASSWORD"):
        assert fails(run(bearer, then=manifest, **{missing: ""})) and SEEN == []
    closed = socket.socket(); closed.bind(("127.0.0.1", 0)); closed_port = closed.getsockname()[1]; closed.close()
    assert fails(run(manifest, ACR_REGISTRY=f"127.0.0.1:{closed_port}"))
    assert fails(run(manifest, SSL_CERT_FILE=str(Path(cert).with_name("untrusted.pem")))) and SEEN == []
    # Credentials go only to an https realm on the registry's own host and port, with no userinfo.
    for realm, scheme in ((f"http://{reg}/oauth2/token", "Bearer"), (f"https://localhost:{port}/oauth2/token", "Bearer"),
            (f"https://127.0.0.1:{other_port}/oauth2/token", "Bearer"), (f"https://{reg}/oauth2/token", "Basic"),
            ("", "Bearer")):
        assert fails(run(challenge(realm, scheme), then=manifest)) and requests() == [(manifest_path, BASIC)]
    # Through this server as an https proxy the registry sits on the default port, so every tunnel is seen.
    proxy = f"http://127.0.0.1:{port}"
    def proxied(registry, realm):
        return run(challenge(realm), then=manifest, out=digest.replace(reg, "acr.test"), ACR_REGISTRY=registry,
            https_proxy=proxy, HTTPS_PROXY=proxy, no_proxy="", NO_PROXY="")
    hop = ("CONNECT acr.test:443", "")
    assert proxied("acr.test", "https://acr.test/oauth2/token") == (0, reused.replace(reg, "acr.test"))
    assert requests() == [hop, (manifest_path, BASIC), hop, (SEEN[3][1], BASIC), hop, (manifest_path, "Bearer " + TOKEN)]
    for registry, realm in (("acr.test", "https://acr.test:0/oauth2/token"), ("acr.test:0", "https://acr.test/oauth2/token"),
            ("acr.test", "https://x@acr.test/oauth2/token"), ("acr.test", "https://@acr.test/oauth2/token")):
        first = (f"CONNECT {registry}" + ("" if ":" in registry else ":443"), "")
        assert fails(proxied(registry, realm)) and requests() == [first, (manifest_path, BASIC)]
    # Exit 0 reuses, 44 builds, and any other probe exit stops the run.
    stub = 'python3() { cat > /dev/null; return "$PROBE"; }\n'
    assert run(None, prefix=stub, PROBE="0") == (0, reused)
    assert run(None, prefix=stub, PROBE="44") == (0, rebuilt)
    for rc in ("1", "2", "43", "45", "127"):
        assert fails(run(None, prefix=stub, PROBE=rc))
def ship_index():
    return [i for i,s in enumerate(scripts) if "az containerapp update" in s][0]
def test_version_reuse_and_tag_guard():
    step = by_id["version"]
    assert gate(step) == CURRENT and steps.index(step) < steps.index(by_id["image"])
    assert "--jq '.[0].tagName // \"\"'" in step["run"]
    fakes = ('gh() { [ -z "${GH_FAIL:-}" ] || return 1; case " $* " in '
        '*" --exclude-drafts "*) printf "%s\\n" "$LATEST_TAG" ;; *) echo v9.9.9 ;; esac; }\n'
        'git() { case "$1" in ' + LS_REMOTE + '*) return 9 ;; esac; }\n')
    def run(latest, refs="", **env):
        return shell(fakes+step["run"], LATEST_TAG=latest, REFS=refs, TARGET_SHA=a, **env)
    assert run("v1.0.3", annotated("v1.0.3", b)) == (0, "version=v1.0.4\ncreate_release=true")
    assert run("v1.0.3", annotated("v1.0.3", a)) == (0, "version=v1.0.3\ncreate_release=false")
    assert run("v1.0.3", light("v1.0.3", a)) == (0, "version=v1.0.3\ncreate_release=false")
    assert run("v1.0.9", light("v1.0.9", b) + light("v1.0.10", a)) == (0, "version=v1.0.10\ncreate_release=true")
    assert run("v1.0.3", light("v1.0.3", b) + annotated("v1.0.4", b))[0] != 0
    assert run("v1.0.3", light("v1.0.3", b) + light("v1.0.4", b))[0] != 0
    assert run("v0.0.0") == (0, "version=v0.0.1\ncreate_release=true")
    big = "9223372036854775807"
    assert run(f"v1.0.{big}") == (0, "version=v1.0.9223372036854775808\ncreate_release=true")
    assert run("") == (0, "version=v0.0.1\ncreate_release=true")
    assert run("", light("v0.0.0", a)) == (0, "version=v0.0.1\ncreate_release=true")
    assert run("", light("v0.0.1", a)) == (0, "version=v0.0.1\ncreate_release=true")
    assert run("", light("v0.0.1", b))[0] != 0
    for latest in ("v1.0.3", ""):
        assert run(latest, GIT_FAIL="1")[0] != 0
        assert run(latest, GH_FAIL="1")[0] != 0
    for bad in ("v1.0", "1.0.3", "v1.0.3-rc1", "v1.0.x", "v1.0.3\nv1.0.4", "v01.0.3", "v1.00.3", "v1.0.03"):
        assert run(bad)[0] != 0
def test_release_publishes_verified_tag():
    step = steps[-1]
    assert step["env"]["VERSION"] == "${{ steps.version.outputs.version }}"
    fakes = ('gh() { printf "gh %s\\n" "$*" >> "$GITHUB_OUTPUT"; }\n'
        'git() { case "$1" in tag|push) printf "git %s\\n" "$*" >> "$GITHUB_OUTPUT"; '
        '[ "$1" = tag ] || [ -z "${PUSH_FAIL:-}" ] ;; ' + LS_REMOTE + '*) return 9 ;; esac; }\n')
    def run(refs="", **env):
        return shell(fakes+step["run"], VERSION="v1.0.4", TARGET_SHA=a, REFS=refs, **env)
    tagged = f"git tag v1.0.4 {a}\ngit push origin refs/tags/v1.0.4"
    released = tagged + "\ngh release create v1.0.4 --verify-tag --title v1.0.4 --generate-notes"
    assert run() == (0, released)
    for refs in (light("v1.0.4", a), annotated("v1.0.4", a)):
        assert run(refs, PUSH_FAIL="1") == (0, released)
    peeled_elsewhere = f"{a}\trefs/tags/v1.0.4\n{b}\trefs/tags/v1.0.4^{{}}\n"
    for refs in ("", light("v1.0.4", b), annotated("v1.0.4", b), peeled_elsewhere):
        assert run(refs, PUSH_FAIL="1")[0] != 0 and run(refs, PUSH_FAIL="1")[1] == tagged
    assert run(light("v1.0.4", a), PUSH_FAIL="1", GIT_FAIL="1")[0] != 0
test_eligibility_and_lock(); test_target_resolution(); test_stale_target_cannot_ship()
test_immutable_image_ships_before_tags(); test_version_reuse_and_tag_guard()
test_release_publishes_verified_tag()
print("deploy contract OK")
'@
```

- [ ] **Step 2: Run red.** `$deployChecks | python -` from repo root: baseline fails `KeyError: 'resolve'`. A YAML parse error or a missing local tool is not the expected red.
- [ ] **Step 3: Implement spec §6A's two jobs.** Preserve triggers and `permissions: contents: write`. Use the exact `resolve.if` above, `id: target`, `RUN_HEAD_SHA` env and `sha` output. Case-sensitive shell `test "$GITHUB_REF" = "refs/heads/main"` (explicit error/exit otherwise); dispatch uses `$GITHUB_SHA`, automatic uses `$RUN_HEAD_SHA`; require `^[0-9a-f]{40}$`. No secret expressions, checkout, or lock in `resolve`. No `always()` on `deploy`.

  In `deploy`, keep all four existing service env values. Wire lock/SHA/checkout exactly as tested. Immediately after checkout run §6A's `id: current` shell step: if `main` lookup fails/is empty, fail; if different, `::notice::` and `deploy=false`; otherwise `deploy=true`. Gate **every** subsequent step with the tested `if:` (retains implicit prior-step success). In order: determine version; validate; Azure login; ACR login; build both local tags using the computed `APP_VERSION`, push **only** `"${ACR_REGISTRY}/${IMAGE_NAME}:${TARGET_SHA}"`; `az containerapp update` using that SHA image and existing env block; push `:latest` on a separate step; create release last with `VERSION: ${{ steps.version.outputs.version }}`, `GH_TOKEN`, and `gh release create "$VERSION" --target "$TARGET_SHA" --title "$VERSION" --generate-notes`. Keep the three credentials in the emptiness loop, not chat ID. Keep **all three** integer validations and both copies of the three variable fallbacks.
  **Review amendment (PR #41).** Supersedes the matching parts of Step 3 and spec §6A. No top-level `permissions`: `resolve` gets `permissions: {}`, `deploy` gets `permissions: { contents: write }`. `deploy.concurrency` is `group: azure-deploy-prod`, `cancel-in-progress: false`, `queue: max`, so an older rerun cannot evict a pending deploy of current `main`. `id: version` rejects a latest tag that is not `vMAJOR.MINOR.PATCH`; reads `refs/tags/<tag>` and `refs/tags/<tag>^{}` with `git ls-remote --tags origin`, preferring the peeled commit; reuses the latest tag with `create_release=false` when it already points to `TARGET_SHA`; otherwise fails when the next tag exists on another commit, and sets `create_release=true`. `id: image` builds and pushes only `build-${TARGET_SHA}-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}`, deploys its pushed digest (or that tag when no digest for this repository is available), and outputs `build` and `ref`. `id: pre_deploy_current` repeats the `main` tip check immediately before `az containerapp update`. Deploy, tag promotion (`:${TARGET_SHA}` then `:latest`, both only after Azure accepts the image) and release are gated on both tip checks; release also needs `create_release == 'true'`.
  **Second review amendment (PR #41).** Supersedes the matching parts of the first amendment. `id: version` reads only published releases (`gh release list --exclude-drafts --limit 1 --json tagName --jq '.[0].tagName // ""'`). With none, the next version is `v0.0.1` and no existing tag is reused. A latest tag must match canonical `^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$`, and the patch is incremented in Python so it cannot overflow. When `create_release` is `false`, `id: image` first pulls `:${TARGET_SHA}`; if its digest belongs to this repository, it deploys that digest without rebuilding and outputs `reused=true`, otherwise it builds as before. Promotion skips re-pushing `:${TARGET_SHA}` for a reused image but always moves `:latest`. The release step creates the version tag at `TARGET_SHA` and pushes it without force. If the push fails, it reads the remote tag (peeled commit first) and stops unless the tag points to `TARGET_SHA`. It then runs `gh release create "$VERSION" --verify-tag --title "$VERSION" --generate-notes`.
  **Third review amendment (PR #41).** Supersedes the image reuse in the second amendment. `id: image` always runs `docker pull "${ACR_REGISTRY}/${IMAGE_NAME}:${TARGET_SHA}"` first, whatever `create_release` is, and keeps its combined output. If the pull succeeds, it deploys that image's digest with `reused=true`, and stops when the digest is missing or belongs to another repository. If the pull fails with output that matches `grep -Eqi 'manifest unknown|not found|name unknown'`, it builds and pushes `build-${TARGET_SHA}-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}` as before, with `reused=false`. Any other pull error is printed and stops the run, so a registry outage never rebuilds over a commit image that already shipped.
  **Fourth review amendment (PR #41).** Supersedes the image lookup in the third amendment. `id: image` first runs `docker manifest inspect "${SHA_IMAGE}"` and keeps its combined output. When the manifest exists, it pulls the image and stops if the pull fails, if the digest is missing or belongs to another repository, or if the image's `.Config.Env` has no exact `APP_VERSION=${APP_VERSION}` line (`grep -Fxq`); otherwise it deploys that digest with `reused=true`. It builds only when the lookup output matches `grep -Eqi 'manifest unknown|no such manifest|name unknown'`. A bare `not found` no longer counts, so a blob or token-service 404 or `docker: command not found` stops the run like any other error.
  **Fifth review amendment (PR #41).** Supersedes the image lookup in the fourth amendment. `docker manifest inspect` reports registry auth errors, unexpected HTTP answers and child-manifest 404s as a missing manifest, so it cannot prove that the tag is absent. `id: image` now takes `ACR_USERNAME` and `ACR_PASSWORD` from secrets and runs an inline standard-library `python3` probe: `GET https://${ACR_REGISTRY}/v2/${IMAGE_NAME}/manifests/${TARGET_SHA}`, accepting Docker v2 manifests and manifest lists and OCI manifests and indexes, without following redirects or child manifests. On a `401` Bearer challenge it sends Basic credentials only to an `https` realm on the registry's own host and port, with the challenge's `service` and `scope`, then retries the `GET` once with the token. HTTP `200` exits `0`: the step keeps the fourth amendment's pull, digest and `APP_VERSION` checks and sets `reused=true`. HTTP `404` whose JSON `errors` list holds a `MANIFEST_UNKNOWN` or `NAME_UNKNOWN` code exits `44`: the step builds as before with `reused=false`. Anything else, such as other statuses or 404 bodies, an untrusted realm, a failed token request, a network or TLS error or missing credentials, prints only the status or error class and exits `1`, and the step stops on any exit code other than `0` or `44`. The contract runs the real probe against a loopback TLS registry whose self-signed certificate it trusts through `SSL_CERT_FILE`, so the workflow has no test hook.
  **Sixth review amendment (PR #41).** Supersedes the matching parts of the fifth amendment. The probe sends the registry credentials as Basic auth on its first `GET` as well, so every `200` or `404` it acts on answers an authenticated request; on a `401` Bearer challenge it exchanges them for a token and retries with `Bearer`. A `404` counts as absent only when its `errors` list is non-empty and every entry is an object whose `code` is `MANIFEST_UNKNOWN` or `NAME_UNKNOWN`, so a 404 that also reports `DENIED` or `UNAUTHORIZED` stops the run. The token realm must carry no userinfo, and only a missing port counts as 443, so a realm or registry port `0` is compared as `0`. The contract also runs its loopback server as an https proxy, so the registry can sit on the default port and every tunnel the probe opens is recorded. The contract above tests all six amendments: it fails one of its six tests against the fifth, fourth, third and second amendments, three against the first and five against the Step 3 workflow.
- [ ] **Step 4: Run green.** `$deployChecks | python -` → `deploy contract OK`. Inspect the version/build/push/`--image` arguments, fallback values and step order against §6A. The tip check is inside the lock, not an atomic lock on Git pushes. Dispatch from `main` remains a manual override; YAML does not secure repo-wide secrets against writers modifying other refs. Protected Environments and runtime health probes are **not** part of this PR.
- [ ] **Step 5: Commit** `ci: deploy the resolved main revision before publishing latest and release`.

### Task 2: Scrub Teamup diagnostics at the logging boundary

**Files:** Modify `apps/bot/events_calendar.py:7-12,67-105,108-142,145-170`; test `apps/bot/tests/test_events_calendar.py:102-199,201-275,278-319`.

**Interfaces:**
- Consumes: `CalendarConfiguration.calendar_key`, `.api_key` (runtime `str | None`); existing `get_events() -> list[Event] | None`, `search_event(event: Event) -> str | None` (actual result), `create_calendar_event(event: Event) -> bool`.
- Produces: `_redact_secrets(text: object) -> str` in `events_calendar.py`; unchanged functional error returns.

- [ ] **Step 1: Write the failing tests.** Patch `events_calendar.CalendarConfiguration` attributes at call time (`calendar_key="unit-key-long"`, `api_key="unit-key"`, public reader `"public-reader"`). Patch `events_calendar.logger.error` and inspect actual rendered messages, e.g. `logging.LogRecord("test", 40, "", 0, args[0], args[1:], None).getMessage()` for each mock call's `.args`; no reliance on root log propagation. Use a valid event as in `TestSearchEvent`. Pin these names/assertions:

```python
# test_redact_empty_keys: calendar_key=None, api_key=""
assert _redact_secrets(ValueError("unchanged")) == "unchanged"
# test_redact_overlapping_keys (both orders of config assignment)
assert _redact_secrets("unit-key-long unit-key public-reader") == "[REDACTED] [REDACTED] public-reader"
# TestSearchEvent.test_search_event_http_error: raise_for_status.side_effect =
# requests.exceptions.HTTPError("500 https://api.teamup.com/unit-key-long/events")
assert search_event(event) is None
response.json.assert_not_called()
# test_get_events_request_error: requests.get raises RequestException containing unit-key-long
assert get_events() is None
# test_create_calendar_event_response_error: mock 400, response.text contains unit-key
assert create_calendar_event(event) is False
# test_date_error_redacts_overlapping_keys: valid end_dt, start_dt="bad-unit-key-long"
assert get_events() is None
# In EACH of the preceding four integration cases:
assert "unit-key" not in logged and "[REDACTED]-long" not in logged
# HTTP failures log only the exception class and status code, so only the date
# diagnostic carries redacted text:
assert ("[REDACTED]" in logged) == (case == "date_error")
```

- [ ] **Step 2: Run red.** `pytest -v tests\test_events_calendar.py -k "redact or http_error or request_error or response_error"` → missing helper and/or raw synthetic keys; correct the old mock rather than accepting a 500 status with a no-op `raise_for_status`.
- [ ] **Step 3: Implement** `_redact_secrets(text: object) -> str`: stringify, filter falsy keys, deduplicate, replace longest first with `[REDACTED]`. Do not include `calendar_reader_key`. Scrub whole interpolated diagnostics: timezone **and** exception, fetch/search HTTP and JSON errors, item parse errors on both paths, create response text/network exceptions. New warnings/errors in T3 must be static or pass this helper. No changes to the root logger, third-party logging, or `main.error_handler`.
- [ ] **Step 4: Run green.** `pytest -v tests\test_events_calendar.py` → all pass; inspect each `logger.error`/`logger.warning` in this module.
- [ ] **Step 5: Commit** `fix: redact Teamup credentials from calendar diagnostics`.

### Task 3: Separate invalid Teamup responses from valid empty weeks

**Files:** Modify `apps/bot/events_calendar.py:44-65,97-105,108-142,145-159`, `apps/bot/utils.py:39-42`; test `apps/bot/tests/test_events_calendar.py:102-319`, `apps/bot/tests/test_utils.py:5-25`; strengthen `apps/bot/tests/test_main.py:298-371` (cache contract at `apps/bot/main.py:775-785`, **do not** change it).

**Interfaces:**
- Consumes: `_redact_secrets(text: object) -> str`; existing `async update_cache(context: ContextTypes.DEFAULT_TYPE) -> None`.
- Produces: `_parse_event(data: object) -> Event`, `_parse_events_response(response_data: object) -> list[Event] | None`, `get_events() -> list[Event] | None`, `search_event(event: Event) -> str | None`, `create_calendar_event(event: Event) -> bool`, `cut_string(string: str | None, length: int) -> str`.

- [ ] **Step 1: Write failing tests.** Base row is `{"id":"7","start_dt":"2024-01-15T20:00:00","end_dt":"2024-01-15T23:00:00"}`. Use `requests.get.return_value.json.return_value` for each body; patch `reader_url="https://teamup.com/public"`. For the cache-level case, mock only HTTP, not `main.get_events`; use real `Cache` with one event and save its previous timestamp.

```python
# test_invalid_events_envelope: bodies None, [], {}, {"events":None}, {"events":{}}
assert get_events() is None
assert search_event(event) is None
# test_invalid_envelope_preserves_cache: {}, {"events":None}, {"events":[]}; await update_cache(context)
malformed = body != {"events": []}
assert context.chat_data["cache"] is cache
assert cache.events == ([event] if malformed else [])
assert (cache.last_update == previous_timestamp) is malformed
# test_skips_bad_items: [None, dict(row,start_dt=7), dict(row,end_dt="invalid"), row]
assert [e.event_id for e in get_events()] == ["7"]
warning.assert_called()  # non-dict item; use events_calendar.logger.warning
# test_skips_date_overflow: _parse_event raises OverflowError on first row, returns event on second
assert get_events() == [event]
# test_parse_event_nullable_text: custom=None, ["x"], or {"url":["x"]}; other text fields None or numbers
assert (parsed.title, parsed.location, parsed.description, parsed.url) == ("", "", "", "")
# test_parse_event_invalid_dates: None/non-dict row, either date missing, "", None or 7
with pytest.raises(ValueError):
    _parse_event(bad_row)
# test_parse_event_id_types: missing, None, "", True, [], 0, 7, "007"
assert parsed.event_id == expected  # respectively "", "", "", "", "", "0", "7", "007"
# test_search_skips_idless_matches: first missing id, then optionally a good row
assert search_event(event) == ("https://teamup.com/public/events/7" if has_good_row else None)
# test_create_calendar_event_null_text: four text attributes None, POST returns 201
assert create_calendar_event(event) is True
assert [payload[k] for k in ("title", "location", "notes")] == ["", "", ""]
assert payload["custom"] == {"url": ""}  # payload = mock_post.call_args.kwargs["json"]
# TestCutString.test_cut_string_none
assert cut_string(None, 10) == ""
```

- [ ] **Step 2: Run red.** `pytest -v tests\test_events_calendar.py tests\test_utils.py::TestCutString tests\test_main.py::TestUpdateCache` → missing `events` acts like `[]`, null/wrong types raise or produce non-string fields, or an ID-less match yields a link.
- [ ] **Step 3: Implement** the interfaces above. `_parse_events_response` requires `dict` with a `list` at `events`, otherwise log error and return `None`; in a valid list skip non-dicts with a warning and catch **only** `(KeyError, ValueError, TypeError, OverflowError)` around individual parses. Log without dumping raw bodies; redact any exception. Keep successful empty `[]` distinct. `_parse_event` checks the row and both nonempty string dates before existing dateutil conversion; only dictionary `custom` and actual strings for `url/title/location/notes`, otherwise `""`. For id keep nonempty `str` or stringify `int` excluding `bool`; all else `""`. Search the parsed items for the **first nonempty** ID, never emit an empty link; API errors and misses both still return `None`. When posting, coalesce title/location/description/url with `or ""` before truncation/serialization; keep 255/255/65535 limits, dates, timezone, subcalendar, HTTP timeout and 201 semantics. `cut_string(None, length)` returns `""`; all other inputs retain current behavior.
- [ ] **Step 4: Run green.** Re-run the exact T3 red command; all pass, including the existing real-empty and existing API-failure cache cases.
- [ ] **Step 5: Commit** `fix: preserve cached events on malformed Teamup responses`.

### Task 4: Validate RA GraphQL data before building an event

**Files:** Modify `apps/bot/ra.py:15-40,43-82`; test `apps/bot/tests/test_ra.py:7-73,76-120`. Caller remains `apps/bot/main.py:302-312`.

**Interfaces:**
- Consumes: existing HTTP/template request and `models.Event`.
- Produces: `get_ra_event(id: str) -> dict | None`, `async process_ra_event(url: str) -> Event | None`; `None` continues to select the existing error reply in `/createevent`.

- [ ] **Step 1: Write failing tests.** Reuse `TestGetRaEvent`'s mock template and POST; **set `response.json.return_value`**, don't fake the fetch function for envelope tests. For processing, patch `ra.get_ra_event`; use the two valid `.000` timestamps from the valid-URL test as defaults.

```python
# test_invalid_graphql_envelope: None, [], {"data":None}, {"data":[]}, {"data":{"event":[]}}, {"data":{"event":None}}
assert get_ra_event("12345") is None
# test_nullable_ra_fields: venue None, "x", {"name":7}; title/content None or non-strings
event = await process_ra_event("https://ra.co/events/12345")
assert isinstance(event, Event)
assert (event.location, event.title, event.description) == ("", "", "")
# test_invalid_ra_times: replace either startTime or endTime with None, "", 7, or "not-a-date"
assert await process_ra_event("https://ra.co/events/12345") is None
```

- [ ] **Step 2: Run red.** `pytest -v tests\test_ra.py` → null `data`/wrong venue raises `AttributeError`, a list event leaks through, or numeric timestamps raise `TypeError`.
- [ ] **Step 3: Implement** both signatures in `ra.py`. Require a dict body, dict `data`, and dict `event`; log malformed envelopes and return `None`. For processing use a dict venue or `{}`; accept only actual strings for `name/title/content`; both dates must be nonempty strings. Log and return `None` on invalid dates; catch `(ValueError, KeyError, TypeError)` around conversion. Keep URL matching, existing date formats, successful `Event` fields, and Dice unchanged.
- [ ] **Step 4: Run green.** `pytest -v tests\test_ra.py` → all pass, including successful conversion and invalid-URL behavior.
- [ ] **Step 5: Commit** `fix: reject malformed RA event data without interrupting creation`.

### Task 5: Apply the same guard first in all ten command handlers

**Files:** Modify `apps/bot/main.py:21-22,75-103,174-180,208-214,253-260,375-381,412-418,447-451,459-467,893-897`; test `apps/bot/tests/test_main.py:529-594,667-684`.

**Interfaces:**
- Consumes: `Update.message`, `Update.effective_chat`, `Update.effective_user`, `ChatType.PRIVATE`, `BotConfiguration.admin_id: int`.
- Produces: `is_old_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool` and `should_ignore_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool`. The existing ten async callbacks retain `(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None` behavior.

- [ ] **Step 1: Write failing tests.** In `TestIsOldCommand` add the first assertion below. In `TestShouldIgnoreCommand` parameterize `message=None/user=None`; private/absent user, private/member 7, private/admin 123456; group/member, supergroup/member; and group/member aged ±120 s. Freeze/choose aware UTC now; patch admin ID to 123456. Default date is fresh. Patch `main.logger.info` and render the logged args as in T2; put `"private text sentinel"` in the mock message text.

```python
# test_is_old_command_no_message
assert is_old_command(update, context) is True
# test_ignore_matrix: expected True, True, True, False, False, False, True, True (in order above)
assert should_ignore_command(update, context) is expected
assert info.call_count == int(expected)
if expected:
    assert reason in logged and "private text sentinel" not in logged
    if user_id is not None:
        assert str(user_id) in logged
# test_guard_first: each of the ten, message=None/user=None; spy on main.should_ignore_command with wraps
await handler(update, context)
guard.assert_called_once_with(update, context)
send.assert_not_awaited(); reply.assert_not_awaited(); reply_html.assert_not_awaited()
# test_private_member_commands_silent: fresh member DM, parameterize help/status
await handler(update, context)
send.assert_not_awaited(); reply.assert_not_awaited(); reply_html.assert_not_awaited()
# test_group_admin_check_unchanged: fresh non-admin group /status
reply.assert_awaited_once_with(admin_access_error_message)
```

- [ ] **Step 2: Run red.** `pytest -v tests\test_main.py -k "is_old_command or ignore_matrix or guard_first or private_member_commands_silent or group_admin_check"` → missing guard, `AttributeError` for absent message/user or an unexpected DM response.
- [ ] **Step 3: Implement** both bool-returning functions in `main.py`. `is_old_command` treats no message as old; keep absolute age **> 60** seconds. Guard order: check `update.message is None` first (not `effective_message`), then private + absent/non-admin user, then age. Log ignored commands exactly once at INFO with reason tokens `non-message`, `private`, or `stale` respectively, and user ID if available; no message text and no pre-check dereference of `.effective_user.id`. Allow otherwise. First executable statement in `rave_command`, `update_command`, `help_command`, `set_command`, `unset_command`, `create_event_command`, `guest_list_command`, `kick_command`, `calendar_command`, `status_command`: `if should_ignore_command(update, context): return`. Move `/rave` and `/help` receive logs below it, delete `/rave`'s duplicate ignore log. Keep existing admin checks **after** it; do not add checks to public handlers.
- [ ] **Step 4: Run green.** `pytest -v tests\test_main.py -k "Command"` → all selected tests pass, including existing fresh-group behavior. Ensure new guard and handler tests live in classes matching this selector.
- [ ] **Step 5: Commit** `fix: ignore edited stale and non-admin private commands`.

### Task 6: Exercise actual Telegram routing and old inline buttons

**Files:** Modify `apps/bot/main.py:351-373,900-958`; test `apps/bot/tests/test_main.py:1-17,554-606` (add `TestHandlerRouting`). Preserve `main.py:960-989` error handling, startup and timers.

**Interfaces:**
- Consumes: `should_ignore_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool` in slash callbacks only; `create_calendar_event(event: Event) -> bool`.
- Produces: `register_handlers(application: Application) -> None`; `async button_click_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None`.

- [ ] **Step 1: Write failing tests.** Register on `Application.builder().token("123:offline").build()` without `initialize()` or polling. Build real `User`, `Chat`, `Message`, `Update` with fresh dates; use `MessageEntity(MessageEntity.BOT_COMMAND, 0, len(command))` for the slash token. Set `context.bot = bot` and `message.set_bot(bot)` with a mock whose `username` is `"unit_bot"` (PTB `check_update` reads it). Select `callbacks = [h.callback for hs in app.handlers.values() for h in hs if h.check_update(update)]`. For callbacks use a real `CallbackQuery` (`inline_message_id` only for no-message case); bind both query and any message to the same mock bot with async `answer_callback_query`, `edit_message_text` and `send_message`. Patch `main.create_calendar_event` and `main.update_cache`. Map `answer/edit/send` to these mocks. Retain the pending `Event` sentinel in the context. No bot network I/O.

```python
# test_command_routing: for supergroup /update and /createevent, private /help, edited /rave
assert callbacks == expected  # [update_command], [create_event_command], [help_command], []
# test_public_group_commands_run: invoke the selected callback as user 7
# /update: patch update_cache, update_announcement with AsyncMock
update_cache.assert_awaited_once_with(context)
update_announcement.assert_awaited_once_with(context, group_id)
# /createevent: include URL entity for https://ra.co/events/7, mock rate limit False, RA returns None
process_ra_event.assert_awaited_once_with("https://ra.co/events/7")
assert send.await_args.kwargs["text"] == event_creation_error_message
# test_routed_private_help: invoke selected /help callback as user 7; then fresh admin 123456
assert send.await_count == int(is_admin)
# test_whois_routing: DM, channel_post, group message, edited supergroup message ("hi #whois")
assert callbacks == ([whois_reply_command] if is_group else [])
# test_old_callback_ack_only: data=duplicate_event_create, no message OR private/non-admin
assert callbacks == [button_click_handler]
await callbacks[0](update, context)
answer.assert_awaited_once(); edit.assert_not_awaited(); send.assert_not_awaited()
create_calendar_event.assert_not_called(); update_cache.assert_not_awaited()
assert context.user_data["event"] is pending
# test_allowed_callback: fresh pending create from private/admin or group/member, create returns True
create_calendar_event.assert_called_once_with(pending)
answer.assert_awaited_once(); edit.assert_awaited_once()
update_cache.assert_awaited_once_with(context)
```

- [ ] **Step 2: Run red.** `pytest -v tests\test_main.py::TestHandlerRouting` → missing `register_handlers`, edited commands/DM `#whois` route, or callbacks have side effects.
- [ ] **Step 3: Implement** `register_handlers(application: Application) -> None` in `main.py`; call it once where the registration block was. Keep all ten command names/callbacks and order, pass `filters=filters.UpdateType.MESSAGE` on **each**. Intersect the existing `filters.Regex(r"(?i)(^|\s+)#whois($|\s+)")` only with `filters.ChatType.GROUPS` (do **not** exclude group edits). Leave join/leave and callback registration intact. In `button_click_handler` await `query.answer()` first; return on `query.message is None`, then on private `query.message.chat.type` with `query.from_user.id != BotConfiguration.admin_id`. Do not call the slash guard, pop `event`, edit or send before these checks. Preserve both create/skip paths in allowed chats.
- [ ] **Step 4: Run green.** `pytest -v tests\test_main.py::TestHandlerRouting` → all pass with real update types and no initialized bot.
- [ ] **Step 5: Commit** `fix: route group introductions and acknowledge ignored buttons`.

### Task 7: Write and read announcement state for the same chat

**Files:** Modify `apps/bot/main.py:481-493,514-529,624-633`; test `apps/bot/tests/test_main.py:103-295,667-769`. `main.py:636-732` supplies the per-chat callback context; retain its update outcomes.

**Interfaces:**
- Consumes: `LAST_ANNOUNCEMENT_UPDATE_KEY = "last_announcement_update"` and `AnnouncementConfiguration.chat_id: int | None`.
- Produces: `record_announcement_update_status(context: ContextTypes.DEFAULT_TYPE, outcome: str, reason: str) -> None`, writing `context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]: dict[str, str]` with `timestamp/outcome/reason`; `async status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None`.

- [ ] **Step 1: Write failing tests.** In **all seven** `TestUpdateAnnouncement` tests change every outcome **and reason** assertion to `context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]`. Seed the old global record plus `update_timers` in the successful-edit path. In `test_status_command_reports_announcement_configuration`, move the sample record into `application.chat_data[-1001234567890]`; in `test_status_command_with_malformed_last_update`, put `{"outcome":"failure"}` in the invoking `chat_data` and keep `failure at unknown`. Add these assertions to new/extended tests (`K = LAST_ANNOUNCEMENT_UPDATE_KEY`; `text` is `reply_html.await_args.args[0]`):

```python
# test_update_removes_only_legacy_status: await an actual update as in successful-edit test
assert context.bot_data == {"update_timers": {-2: True}}
assert context.chat_data[K]["outcome"] == "success"
assert set(context.chat_data[K]) == {"timestamp", "outcome", "reason"}
# test_status_uses_configured_chat: admin DM B; A=success, 2 events, id 222; B=failure, 1 event, id 333
assert all(s in text for s in ("Cache: 2 events loaded", "Announcement message: 222", "success at A-time"))
assert all(s not in text for s in ("Cache: 1 events loaded", "Announcement message: 333", "B-time"))
# test_status_configured_chat_unavailable: A absent OR A=[], B populated as above, plus legacy record
assert all(s in text for s in ("Cache: Not initialized", "Announcement message: Not initialized",
                               "Last announcement update: Not recorded"))
assert all(s not in text for s in ("333", "B-time", "legacy-time"))
# test_status_ignores_legacy_only: chat_id=None, no local record, bot_data[K] includes legacy-time
assert "Last announcement update: Not recorded" in text and "legacy-time" not in text
```

- [ ] **Step 2: Run red.** `pytest -v tests\test_main.py -k "UpdateAnnouncement or status or removes_only_legacy"` → per-chat key missing, legacy status visible or invoking chat's data used.
- [ ] **Step 3: Implement** `record_announcement_update_status` using the existing UTC timestamp format; **write per chat first**, then `context.bot_data.pop(K, None)` (use the real key constant). `status_command` uses `context.chat_data` only when no chat is configured. Otherwise use `application.chat_data.get(chat_id)` only if both container and entry are `Mapping`, else `{}`; do not index-create. Read cache, announcement ID and status **only** from that mapping. No legacy fallback, eager migration, schema change or timer edits; keep existing disabled/job/status wording.
- [ ] **Step 4: Run green.** Re-run the T7 red command → all pass; both job and explicit `/update` share the existing write path.
- [ ] **Step 5: Commit** `fix: isolate announcement status and retire the unscoped record`.

### Task 8: Escape HTML at rendering boundaries and render the kick mention

**Files:** Modify `apps/bot/models.py:1-24`, `apps/bot/utils.py:1-4,51-52`, `apps/bot/main.py:1-7,431-436,469-473,519-529`; test `apps/bot/tests/test_models.py:6-55`, `apps/bot/tests/test_utils.py:45-54`, `apps/bot/tests/test_main.py:554-606,667-769`.

**Interfaces:**
- Consumes: T7 per-chat `dict[str, str]`; existing `models.Event` and `models.Cache` persisted under those same module/class names.
- Produces: `Event.__str__(self) -> str`, `get_mention(user_id: int, name: str | None) -> str`, and HTML-safe output in `async status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None` and `async kick_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None`. No public model shape change.

- [ ] **Step 1: Write failing tests.** Use Jan 15 event start. For the persistence regression, generate trusted test bytes **before editing models** with baseline classes, not by round-tripping the new implementation: in `apps\bot`, construct `Event(None,"2024-01-15T20:00:00","2024-01-15T23:00:00",None,None,"")` inside `Cache(datetime.datetime(2024,1,1),[event])`. Print `base64.b64encode(pickle.dumps({"chat_data":{-1:{"cache":cache}},"user_data":{},"bot_data":{"last_announcement_update":{"outcome":"old"}},"conversations":{},"callback_data":None}, protocol=4)).decode()` and embed that **synthetic** literal in the test. Write decoded bytes only to pytest `tmp_path / "bot_data"`, instantiate `PicklePersistence(filepath=path)`, `set_bot` with an offline `ExtBot("123:offline")`, and read `cache = (await persistence.get_chat_data())[-1]["cache"]`. Never open a production pickle.

```python
# test_event_escapes_text_and_href: title='<3 & "T"', location="A > 'B'", url contains a quote and ampersand
url_text = "https://ra.co/events/7?q=&quot;x&quot;&amp;p=1"
assert str(event) == (f'<b>15.01</b> - &lt;3 &amp; &quot;T&quot; @ A &gt; &#x27;B&#x27; - '
                      f'<a href="{url_text}">{url_text}</a>')
# test_legacy_pickle_renders_null_fields
assert str(cache.events[0]) == '<b>15.01</b> -  @  - <a href=""></a>'
assert set(vars(cache)) == {"last_update", "events"}
# TestGetMention.test_get_mention_with_special_chars and test_mention_tags_and_missing_name
assert get_mention(123456, "John & Doe") == "<a href='tg://user?id=123456'>John &amp; Doe</a>"
assert get_mention(1, "<b>x</b>") == "<a href='tg://user?id=1'>&lt;b&gt;x&lt;/b&gt;</a>"
assert get_mention(42, None) == "<a href='tg://user?id=42'>42</a>"
# test_status_escapes_dynamic_fields: APP_VERSION='<v&"', outcome='<ok>', timestamp='t&', reason="<b>&'"
assert "Version: &lt;v&amp;&quot;" in text
assert "Last announcement update: &lt;ok&gt; at t&amp; (&lt;b&gt;&amp;&#x27;)" in text
# test_kick_sends_html_mention: admin, MENTION -> "@guest", chat_data["@guest"]=7, job removal succeeds
send.assert_awaited_once_with(chat_id=group_id, text=kick_message.format(name=get_mention(7, "@guest")),
                              parse_mode=ParseMode.HTML)
```

- [ ] **Step 2: Run red.** `pytest -v tests\test_models.py tests\test_utils.py tests\test_main.py -k "event_escapes or legacy_pickle or mention or status_escapes or kick_sends"` → raw interpolations, `"None"` or missing HTML parse mode.
- [ ] **Step 3: Implement** `html.escape(value, quote=True)` at output only. In `Event.__str__`, coalesce title/location/url via `or ""`, escape URL once, use the result in **both** `href` and link text; preserve date/punctuation. For `get_mention` escape `str(name)` or `str(user_id)` when name is `None`; keep `tg://user?id=<int>`. In `/status` escape app version, outcome, timestamp and optional reason after existing defaults (convert to string before escaping); keep static markup untouched. Add **only** `parse_mode=ParseMode.HTML` to `/kick`'s existing successful `send_message`, not its moderation semantics. No changes to model attributes, URL validation, plain-text duplicate replies, reader link or `text.py`.
- [ ] **Step 4: Run green.** Re-run T8 red command and `pytest -v tests\test_models.py tests\test_utils.py::TestGetMention` → all pass, including ordinary strings and legacy bytes.
- [ ] **Step 5: Commit** `fix: escape Telegram HTML and render kick mentions as links`.

### Task 9: Emit each INFO message once, including after reload

**Files:** Modify `apps/bot/utils.py:7-36`; test `apps/bot/tests/test_utils.py:1-5` (add `TestLogger`).

**Interfaces:**
- Consumes: `LoggingConfiguration.json_format: bool`; existing `JsonFormatter.format(self, record: logging.LogRecord) -> str`.
- Produces: `utils.logger: logging.Logger` at `logging.INFO`, `propagate=False`, one stdout handler.

- [ ] **Step 1: Write `TestLogger.test_info_once_after_reload`**, parameterized for `LOG_JSON_FORMAT=false,true`. Use `subprocess.run([sys.executable,"-c", script], env={**os.environ,"LOG_JSON_FORMAT":value}, capture_output=True, text=True, check=True)` in the bot directory; isolate logger setup from pytest capture and the other tests. The child runs `logging.basicConfig(level=logging.INFO, stream=sys.stdout)` then imports and reloads `utils`:

```python
# child script assertions, followed by the single call
assert utils.logger.level == logging.INFO
assert utils.logger.propagate is False
assert len(utils.logger.handlers) == 1
utils.logger.info("phase1-info")
# parent assertions
lines = result.stdout.splitlines()
assert len(lines) == 1 and result.stderr == ""
assert (json.loads(lines[0])["message"] if value == "true" else lines[0].split(" - ")[-1]) == "phase1-info"
```

- [ ] **Step 2: Run red.** `pytest -v tests\test_utils.py::TestLogger` → child assertion fails on explicit level, propagation or duplicate handlers.
- [ ] **Step 3: Implement** the setup in `utils.py`: add/configure the existing formatted stdout handler only if `not logger.handlers`; set `logger.setLevel(logging.INFO)` and `logger.propagate = False` independently of that condition. Preserve text/JSON formatters and the existing handler threshold. Existing INFO lines now include user IDs/public event data; do not introduce new INFO messages except the T5 guard.
- [ ] **Step 4: Run green.** `pytest -v tests\test_utils.py::TestLogger` → both formats emit exactly one line even with a root handler.
- [ ] **Step 5: Commit** `fix: emit bot info logs once without root propagation`.

### Task 10: Verify the full branch and define the first-deploy check

**Files:** Verify `.github/workflows/azure-deploy.yml:1-139` and all files in File Structure; reference `.github/workflows/test.yml:25-48,58-85`. No production credentials, live deploy, or code edits in this task.

**Interfaces:**
- Consumes: T1's `jobs.resolve.outputs.sha`/`steps.current.outputs.deploy`, all T2–T9 interfaces and the approved CI environment.
- Produces: CI-parity pass/fail evidence for the implementation commit and a separate, post-merge operational check.

- [ ] **Step 1: Verify runtime and environment.** In a Python 3.11 environment with `apps\bot\requirements.txt` and CI's existing `flake8`/`black`, run the following from the repo root. Use the same environment for earlier bot tasks:

```powershell
Set-Location apps\bot
$env:ENVIRONMENT='dev'
$env:BOT_TOKEN='dummy_token'
$env:BOT_TOKEN_DEV='dummy_dev_token'
$env:TEAMUP_API_KEY='dummy_api_key'
$env:TEAMUP_API_KEY_DEV='dummy_dev_api_key'
$env:TEAMUP_CALENDAR_KEY='dummy_calendar_key'
$env:TEAMUP_CALENDAR_KEY_DEV='dummy_dev_calendar_key'
$env:TEAMUP_CALENDAR_READER_KEY='dummy_reader_key'
$env:TEAMUP_SUBCALENDAR_ID='dummy_subcalendar_id'
$env:ADMIN_ID='123456'
$env:RA_QUERY_TEMPLATE_PATH='graphql_query_template.json'
python -c "import sys,telegram; assert sys.version_info[:2] == (3,11) and telegram.__version__ == '20.6'"
```

- [ ] **Step 2: Run CI exactly.** Stop on a nonzero exit; the second flake8 command reports warnings only. All collected tests must pass and Black must report no changes.

```powershell
flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics
flake8 . --count --exit-zero --max-complexity=10 --max-line-length=127 --statistics
black --check --diff .
pytest -v --tb=short
```

- [ ] **Step 3: Validate workflow syntax and behavior from repo root.** Use the YAML-capable host Python as in T1: `python -c "import yaml,pathlib; yaml.compose(pathlib.Path('.github/workflows/azure-deploy.yml').read_text()); print('YAML OK')"` then T1's `$deployChecks | python -`. Expect `YAML OK` and `deploy contract OK`. If `Get-Command actionlint -ErrorAction SilentlyContinue` finds it, also run `actionlint .github\workflows\azure-deploy.yml`. Do not add a package to the project. Verify that a failed Azure step cannot run the later latest/release steps (implicit `success()`), stale skips have no publishing steps, and no secret-bearing step precedes the guard.
- [ ] **Step 4: Inspect the one-PR delta and record evidence.** From repo root: `git diff --check main...HEAD`, `git --no-pager diff --stat main...HEAD`, `git status --short`. No whitespace errors, unrelated diffs, schema changes, new dependencies or uncommitted changes. Record interpreter/PTB, counts and check exits; the design's 84 tests on Python 3.13/PTB 22.6 are a **baseline**, not CI-parity evidence. No empty verification commit.
- [ ] **Step 5: After the authorized merge, verify the first eligible `workflow_run` in Actions** (not a pre-merge gate and not a request to dispatch). Compare `Test and Lint` push head SHA to checkout, SHA-tagged build and the Container Apps image; `:latest` must resolve to the same image digest and the release's **version tag commit** must equal the tested SHA. Confirm Azure update exited zero before latest push and release. A failed deploy may leave the SHA image, not a new `:latest` or release; version is reusable. If release alone failed, reconcile against the deployed SHA (check any existing tag's commit before reusing it) rather than rolling back or moving a tag blindly.

**Coverage index:** §6A → T1/T10; §6B → T5/T6; §6C → T7; §6D → T2/T3; §6E → T9; §6F/G → T8; §6H → T3/T4. §7 regressions live beside their owning changes, with CI and first-deploy checks in T10. §9 pickle compatibility is exercised against baseline bytes in T8, and the five Review Focus cases are pinned by name in T1, T2, T3, T6 and T7.
