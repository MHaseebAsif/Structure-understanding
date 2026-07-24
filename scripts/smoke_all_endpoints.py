"""
Hit every public API route + Compass capability commands against a live stack.
Logs JSON lines to stdout and writes scripts/smoke_endpoint_report.json.

Usage (dev stack on :8000):
  .\\.venv\\Scripts\\python.exe scripts\\smoke_all_endpoints.py
  .\\.venv\\Scripts\\python.exe scripts\\smoke_all_endpoints.py --base http://localhost:8000
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

BASE = "http://localhost:8000"
REPORT_PATH = Path(__file__).resolve().parent / "smoke_endpoint_report.json"


def log(event: str, **extra: Any) -> None:
    row = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event": event,
        **extra,
    }
    print(json.dumps(row, default=str), flush=True)


def call(
    client: httpx.Client,
    results: list[dict[str, Any]],
    method: str,
    path: str,
    *,
    expect: int | set[int] | None = 200,
    json_body: dict | None = None,
    headers: dict | None = None,
    note: str = "",
) -> httpx.Response:
    url = path if path.startswith("http") else f"{client.base_url}{path}"
    started = time.perf_counter()
    try:
        response = client.request(
            method, path, json=json_body, headers=headers, timeout=60.0
        )
    except Exception as exc:  # noqa: BLE001
        entry = {
            "method": method,
            "path": path,
            "ok": False,
            "error": str(exc),
            "note": note,
            "ms": round((time.perf_counter() - started) * 1000, 1),
        }
        results.append(entry)
        log("endpoint_error", **entry)
        raise

    expected = {expect} if isinstance(expect, int) else (expect or set())
    ok = (not expected) or (response.status_code in expected)
    body_preview: Any
    try:
        body_preview = response.json()
    except Exception:  # noqa: BLE001
        text = response.text or ""
        body_preview = text[:500]

    entry = {
        "method": method,
        "path": path,
        "status": response.status_code,
        "ok": ok,
        "expected": sorted(expected) if expected else None,
        "note": note,
        "ms": round((time.perf_counter() - started) * 1000, 1),
        "body": body_preview,
    }
    results.append(entry)
    log(
        "endpoint",
        method=method,
        path=path,
        status=response.status_code,
        ok=ok,
        note=note,
        ms=entry["ms"],
        body_preview=_shrink(body_preview),
    )
    return response


def _shrink(body: Any, limit: int = 400) -> Any:
    text = json.dumps(body, default=str) if not isinstance(body, str) else body
    return text if len(text) <= limit else text[:limit] + "…"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=BASE)
    args = parser.parse_args()

    results: list[dict[str, Any]] = []
    stamp = int(time.time())
    email = f"smoke-{stamp}@example.com"
    password = "password123"
    name = f"Smoke Tenant {stamp}"

    log("smoke_start", base=args.base, email=email)

    with httpx.Client(base_url=args.base, timeout=60.0, follow_redirects=False) as client:
        # --- Health / Auth ---
        call(client, results, "GET", "/health", expect={200, 404}, note="health")
        # Some apps use /health elsewhere — still try root probe.
        signup = call(
            client,
            results,
            "POST",
            "/auth/signup",
            json_body={"name": name, "email": email, "password": password},
            expect=200,
            note="signup",
        )
        if signup.status_code != 200:
            log("smoke_abort", reason="signup_failed", body=signup.text[:500])
            REPORT_PATH.write_text(
                json.dumps({"results": results}, indent=2, default=str),
                encoding="utf-8",
            )
            return 1
        token = signup.json()["access_token"]
        auth = {"Authorization": f"Bearer {token}"}

        call(
            client,
            results,
            "POST",
            "/auth/login",
            json_body={"email": email, "password": password},
            expect=200,
            note="login",
        )
        me = call(client, results, "GET", "/auth/me", headers=auth, expect=200, note="me")
        me_body = me.json()
        log("auth_me", **me_body)

        # --- CRM (OAuth routes; authorize redirects) ---
        call(
            client,
            results,
            "GET",
            "/crm/status",
            headers=auth,
            expect=200,
            note="crm_status",
        )
        call(
            client,
            results,
            "GET",
            "/crm/contacts",
            headers=auth,
            expect={200, 403},
            note="crm_contacts",
        )
        authz = call(
            client,
            results,
            "GET",
            "/crm/hubspot/authorize",
            headers=auth,
            expect={302, 422, 500},
            note="crm_authorize_redirect_or_config",
        )
        if authz.status_code == 302:
            log("crm_authorize_location", location=authz.headers.get("location"))

        call(
            client,
            results,
            "GET",
            "/crm/hubspot/callback",
            expect={422, 401},
            note="crm_callback_missing_params",
        )
        call(
            client,
            results,
            "POST",
            "/crm/hubspot/webhook",
            json_body=[],
            expect={401, 422},
            note="crm_webhook_bad_sig",
        )

        # --- Product APIs (sandbox => crm_connected true) ---
        call(client, results, "GET", "/pipelines", headers=auth, expect=200, note="list_pipelines")
        call(
            client,
            results,
            "GET",
            "/tenant/quota",
            headers=auth,
            expect=200,
            note="tenant_quota",
        )

        create = call(
            client,
            results,
            "POST",
            "/pipelines",
            headers=auth,
            json_body={
                "industry": "yoga studios",
                "company_size": "1-50",
                "location": "Austin",
                "keywords": ["yoga"],
                "target_count": 5,
            },
            expect={201, 403, 429},
            note="create_pipeline",
        )
        pipeline_id: int | None = None
        if create.status_code == 201:
            pipeline_id = int(create.json()["id"])
            log("pipeline_created", pipeline_id=pipeline_id)

            call(
                client,
                results,
                "GET",
                f"/pipelines/{pipeline_id}",
                headers=auth,
                expect=200,
                note="get_pipeline",
            )
            call(
                client,
                results,
                "GET",
                f"/pipelines/{pipeline_id}/cost",
                headers=auth,
                expect=200,
                note="pipeline_cost",
            )
            call(
                client,
                results,
                "GET",
                f"/pipelines/{pipeline_id}/leads",
                headers=auth,
                expect=200,
                note="list_leads",
            )
            # Cancel so we don't burn the whole agent run during smoke.
            call(
                client,
                results,
                "POST",
                f"/pipelines/{pipeline_id}/cancel",
                headers=auth,
                expect={200, 422},
                note="cancel_pipeline",
            )

        # --- Voice / Compass registry ---
        caps = call(
            client,
            results,
            "GET",
            "/voice/capabilities",
            headers=auth,
            expect=200,
            note="voice_capabilities",
        )
        capabilities = (caps.json() or {}).get("capabilities") or []
        log("compass_capabilities_count", count=len(capabilities))
        for c in capabilities:
            log(
                "compass_capability",
                key=c.get("key"),
                description=c.get("description"),
                examples=c.get("trigger_examples"),
            )

        # Intent extraction (may hit live OpenAI if key present).
        intent = call(
            client,
            results,
            "POST",
            "/voice/intent",
            headers=auth,
            json_body={
                "transcript": "find me 10 SaaS companies in Austin with 10-50 employees"
            },
            expect={200, 502},
            note="voice_intent",
        )

        # Compass commands — exercise match + dispatch + audit log.
        compass_transcripts = [
            ("list_recent_pipelines", "list my pipelines"),
            ("check_quota_status", "how's my quota"),
            ("list_capabilities", "what can you do compass"),
            ("list_command_history", "show past voice commands"),
            ("run_pipeline", "find me 5 yoga studios in Austin"),
        ]
        if pipeline_id is not None:
            compass_transcripts.extend(
                [
                    (
                        "check_pipeline_status",
                        f"check status of pipeline {pipeline_id}",
                    ),
                    ("read_top_leads", f"read top leads for pipeline {pipeline_id}"),
                    ("get_pipeline_cost", f"how much did pipeline {pipeline_id} cost"),
                ]
            )

        command_ids: list[int] = []
        for key, transcript in compass_transcripts:
            resp = call(
                client,
                results,
                "POST",
                "/voice/compass/command",
                headers=auth,
                json_body={"transcript": transcript},
                expect={200, 422, 403, 502},
                note=f"compass:{key}",
            )
            if resp.status_code == 200:
                body = resp.json()
                cid = (
                    body.get("command_id")
                    or body.get("command_log_id")
                    or body.get("id")
                )
                log(
                    "compass_dispatch",
                    expected_key=key,
                    matched=body.get("matched_capability"),
                    status=body.get("status"),
                    command_id=cid,
                    pipeline_run_id=body.get("pipeline_run_id"),
                    spoken_reply=_shrink(body.get("spoken_reply")),
                    body=_shrink(body),
                )
                if cid:
                    command_ids.append(int(cid))
                    # Give background dispatch / TTS a moment.
                    time.sleep(1.2)
                    call(
                        client,
                        results,
                        "GET",
                        f"/voice/compass/audio/{cid}",
                        headers=auth,
                        expect={200, 404, 502},
                        note=f"compass_audio:{key}",
                    )

        history = call(
            client,
            results,
            "GET",
            "/voice/commands?limit=50",
            headers=auth,
            expect=200,
            note="voice_command_history",
        )
        hist_body = history.json()
        log(
            "compass_audit_trail",
            total=hist_body.get("total"),
            commands=[
                {
                    "id": c.get("id"),
                    "transcript": c.get("transcript"),
                    "matched_capability": c.get("matched_capability"),
                    "status": c.get("status"),
                    "pipeline_run_id": c.get("pipeline_run_id"),
                    "status_history": c.get("status_history"),
                }
                for c in (hist_body.get("commands") or [])[:20]
            ],
        )

        call(
            client,
            results,
            "POST",
            "/crm/disconnect",
            headers=auth,
            expect=200,
            note="crm_disconnect",
        )

    passed = sum(1 for r in results if r.get("ok"))
    failed = [r for r in results if not r.get("ok")]
    report = {
        "base": args.base,
        "email": email,
        "summary": {
            "total": len(results),
            "passed": passed,
            "failed": len(failed),
        },
        "failures": failed,
        "results": results,
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    log("smoke_done", **report["summary"], report=str(REPORT_PATH))

    if failed:
        log("smoke_failures", failures=[
            {"method": f["method"], "path": f["path"], "status": f.get("status"), "note": f.get("note")}
            for f in failed
        ])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
