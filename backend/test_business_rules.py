import getpass
import io
import json
import sys
import zipfile
from uuid import uuid4

import httpx

BASE_URL = "http://127.0.0.1:8000"
LOGIN_PATH = "/api/v1/auth/login"  # зміни, якщо в auth.py інший шлях
TEST_PWD = "TestPass123!"


def check(resp: httpx.Response, expected: int | tuple[int, ...], label: str) -> httpx.Response:
    ok_codes = (expected,) if isinstance(expected, int) else expected
    if resp.status_code not in ok_codes:
        print(f"[FAIL] {label}: очікувалось {ok_codes}, отримано {resp.status_code}")
        print("       Відповідь:", resp.text[:500])
        sys.exit(1)
    print(f"[OK]   {label} ({resp.status_code})")
    return resp


def login(client: httpx.Client, email: str, password: str) -> dict[str, str]:
    resp = client.post(LOGIN_PATH, data={"username": email, "password": password})
    check(resp, 200, f"Login {email}")
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def main() -> None:
    admin_email = input("Email admin: ").strip()
    admin_password = getpass.getpass("Пароль admin: ")
    tag = uuid4().hex[:6]

    with httpx.Client(base_url=BASE_URL, timeout=60.0) as client:
        # 0. Вхід admin і початковий шифрований бекап для чистого відкату в кінці
        admin_h = login(client, admin_email, admin_password)
        admin_me = check(client.get("/api/v1/auth/me", headers=admin_h), 200, "GET /auth/me (admin)").json()

        r_init_exp = check(client.get("/api/v1/admin/export", headers=admin_h), 200, "BR-12: початковий /admin/export")
        assert r_init_exp.headers.get("x-backup-encrypted") == "fernet", "Немає заголовка X-Backup-Encrypted: fernet"
        initial_backup = r_init_exp.content
        initial_plain_sha = r_init_exp.headers["x-backup-plain-sha256"]
        assert not zipfile.is_zipfile(io.BytesIO(initial_backup)), "Бекап НЕ зашифровано — відкрився як звичайний ZIP!"
        print("[OK]   Бекап зашифрований (Fernet, не читається як звичайний ZIP)")

        # Створюємо 4 ізольованих тестових користувачів
        def make_user(prefix: str, role: str) -> tuple[dict, dict[str, str]]:
            email = f"{prefix}-{tag}@proofbase.ua"
            u = check(
                client.post(
                    "/api/v1/users/",
                    headers=admin_h,
                    json={
                        "email": email,
                        "password": TEST_PWD,
                        "full_name": f"Test {prefix} {tag}",
                        "role": role,
                    },
                ),
                201,
                f"Створення {role} ({email})",
            ).json()
            return u, login(client, email, TEST_PWD)

        eng_u, eng_h = make_user("eng", "engineer")
        rev_u, rev_h = make_user("rev", "reviewer")
        mgr_u, mgr_h = make_user("mgr", "manager")
        gdpr_u, gdpr_h = make_user("gdpr", "engineer")

        # 1. Створення виробу, чеклісту (REQ-01, REQ-02), протоколу та вимірювань
        product = check(
            client.post(
                "/api/v1/products/",
                headers=eng_h,
                json={
                    "serial_number": f"SN-LAB3-{tag}",
                    "name": f"Test Board {tag}",
                    "qr_code": f"QR-LAB3-{tag}",
                    "description": "Smoke test ЛР №3",
                },
            ),
            201,
            "POST /products/",
        ).json()

        checklist = check(
            client.post(
                "/api/v1/checklists/",
                headers=eng_h,
                json={
                    "title": f"Checklist Lab3 {tag}",
                    "description": "BR-5/7/9 test",
                    "requirements": [
                        {"code": "REQ-01", "title": "Вимога 1", "is_mandatory": True},
                        {"code": "REQ-02", "title": "Вимога 2", "is_mandatory": True},
                    ],
                },
            ),
            201,
            "POST /checklists/",
        ).json()
        req1_id, req2_id = checklist["requirements"][0]["id"], checklist["requirements"][1]["id"]

        protocol = check(
            client.post(
                "/api/v1/protocols/",
                headers=eng_h,
                json={
                    "product_id": product["id"],
                    "checklist_id": checklist["id"],
                    "title": f"Protocol Lab3 {tag}",
                    "conditions": "22 C, 12 V",
                    "min_temp_c": 15.0,
                    "max_temp_c": 65.0,
                    "min_current_a": 0.1,
                    "max_current_a": 2.0,
                },
            ),
            201,
            "POST /protocols/",
        ).json()
        pid = protocol["id"]

        m_ok = check(
            client.post(
                f"/api/v1/protocols/{pid}/measurements",
                headers=eng_h,
                json={"device_id": "ESP32-TEST", "temperature_c": 40.0, "current_a": 1.0},
            ),
            201,
            "POST measurement (в межах)",
        ).json()
        check(
            client.post(f"/api/v1/protocols/{pid}/measurements/{m_ok['id']}/sign", headers=eng_h),
            200,
            "POST measurement sign",
        )
        check(
            client.post(
                f"/api/v1/protocols/{pid}/measurements",
                headers=eng_h,
                json={"device_id": "ESP32-TEST", "temperature_c": 95.0, "current_a": 1.0},
            ),
            201,
            "POST measurement (за межами допусків, непідписане)",
        )

        # 2. BR-7 (порожній протокол) + BR-9 (порожнє досьє -> 409)
        comp0 = check(
            client.get(f"/api/v1/documents/protocols/{pid}/completeness", headers=eng_h),
            200,
            "BR-7: completeness (порожній протокол)",
        ).json()
        assert comp0["is_complete"] is False
        assert len(comp0["requirements_without_evidence"]) == 2
        assert comp0["protocol_without_approved_document"] is True
        assert len(comp0["measurements_out_of_limits"]) == 1
        assert len(comp0["unsigned_measurements"]) == 1

        check(
            client.post("/api/v1/dossiers/", headers=mgr_h, json={"protocol_id": pid, "include_files": False}),
            409,
            "BR-9: досьє без схвалених даних -> 409",
        )

        # 3. Докази (ev1 approved, ev2 замінено на ev2b pending)
        def upload_ev(uuid_suffix: str, req_id: int, replaces: int | None = None) -> dict:
            data = {
                "client_uuid": f"ev-{tag}-{uuid_suffix}",
                "product_id": str(product["id"]),
                "protocol_id": str(pid),
                "requirement_id": str(req_id),
            }
            if replaces is not None:
                data["replaces_evidence_id"] = str(replaces)
            r = client.post(
                "/api/v1/evidences/",
                headers=eng_h,
                data=data,
                files={"file": (f"{uuid_suffix}.txt", f"evidence-{uuid_suffix}".encode(), "text/plain")},
            )
            return check(r, 201, f"POST /evidences/ ({uuid_suffix})").json()

        ev1 = upload_ev("req1", req1_id)
        ev2 = upload_ev("req2-old", req2_id)
        ev2b = upload_ev("req2-new", req2_id, replaces=ev2["id"])

        check(
            client.post(
                "/api/v1/approvals/",
                headers=rev_h,
                json={"evidence_id": ev1["id"], "decision": "approved", "comment": "OK"},
            ),
            201,
            "Approve ev1 (reviewer)",
        )

        # 4. BR-5: нова версія документа скасовує погоджену v1 -> superseded
        def upload_doc(name: str) -> dict:
            r = client.post(
                "/api/v1/documents/versions",
                headers=eng_h,
                data={"protocol_id": str(pid), "doc_type": "protocol"},
                files={"file": (name, f"doc-{name}".encode(), "text/plain")},
            )
            return check(r, 201, f"POST /documents/versions ({name})").json()

        doc1 = upload_doc("protocol_v1.txt")
        check(
            client.post(
                "/api/v1/approvals/",
                headers=eng_h,
                json={"document_version_id": doc1["id"], "decision": "approved", "comment": "self"},
            ),
            409,
            "BR-5: самопогодження doc1 -> 409",
        )
        check(
            client.post(
                "/api/v1/approvals/",
                headers=rev_h,
                json={"document_version_id": doc1["id"], "decision": "approved", "comment": "v1 ok"},
            ),
            201,
            "Approve doc1 (reviewer)",
        )

        doc2 = upload_doc("protocol_v2.txt")
        versions = check(
            client.get(f"/api/v1/documents/versions?protocol_id={pid}&doc_type=protocol", headers=eng_h),
            200,
            "GET /documents/versions",
        ).json()
        doc1_state = next(d["status"] for d in versions if d["id"] == doc1["id"])
        assert doc1_state == "superseded", f"doc1 мав стати 'superseded', а є '{doc1_state}'"
        print("[OK]   BR-5: doc1 автоматично перейшов у 'superseded'")

        check(
            client.post(
                "/api/v1/approvals/",
                headers=rev_h,
                json={"document_version_id": doc1["id"], "decision": "approved", "comment": "late"},
            ),
            409,
            "BR-5: погодження superseded doc1 -> 409",
        )
        check(
            client.post(
                "/api/v1/approvals/",
                headers=rev_h,
                json={"document_version_id": doc2["id"], "decision": "approved", "comment": "v2 ok"},
            ),
            201,
            "Approve doc2 (reviewer)",
        )

        # Повторна перевірка BR-7 після погоджень
        comp1 = check(
            client.get(f"/api/v1/documents/protocols/{pid}/completeness", headers=eng_h),
            200,
            "BR-7: completeness (після погоджень)",
        ).json()
        assert comp1["requirements_without_evidence"] == []
        assert [e["evidence_id"] for e in comp1["evidences_without_approval"]] == [ev2b["id"]]
        assert comp1["protocol_without_approved_document"] is False
        assert comp1["approved_documents_count"] == 1
        assert len(comp1["measurements_out_of_limits"]) == 1
        assert comp1["is_complete"] is False
        print("[OK]   BR-7: усі 4 групи перевіряються коректно")

        # 5. Ролі для досьє та LLM + BR-9 (фільтрація manifest.json і ZIP)
        check(client.post("/api/v1/dossiers/", headers=eng_h, json={"protocol_id": pid}), 403, "RBAC: engineer POST /dossiers/ -> 403")
        check(client.post("/api/v1/dossiers/", headers=rev_h, json={"protocol_id": pid}), 403, "RBAC: reviewer POST /dossiers/ -> 403")
        check(client.get("/api/v1/dossiers/", headers=eng_h), 403, "RBAC: engineer GET /dossiers/ -> 403")

        check(client.post("/api/v1/llm-reviews/", headers=eng_h, json={"protocol_id": pid}), 403, "RBAC: engineer POST /llm-reviews/ -> 403")
        check(client.post("/api/v1/llm-reviews/", headers=rev_h, json={"protocol_id": pid}), 403, "RBAC: reviewer POST /llm-reviews/ -> 403")
        check(client.get("/api/v1/llm-reviews/", headers=eng_h), 403, "RBAC: engineer GET /llm-reviews/ -> 403")
        check(client.get("/api/v1/llm-reviews/", headers=rev_h), 200, "RBAC: reviewer GET /llm-reviews/ -> 200")

        r_llm = client.post("/api/v1/llm-reviews/", headers=mgr_h, json={"protocol_id": pid})
        if r_llm.status_code == 201:
            print("[OK]   RBAC: manager POST /llm-reviews/ (201, Ollama онлайн)")
        elif r_llm.status_code == 503:
            print("[WARN] RBAC: manager POST /llm-reviews/ (503, Ollama офлайн — права доступу пройшли)")
        else:
            check(r_llm, 201, "RBAC: manager POST /llm-reviews/")

        dossier = check(
            client.post("/api/v1/dossiers/", headers=mgr_h, json={"protocol_id": pid, "include_files": True}),
            201,
            "BR-9: manager POST /dossiers/ (include_files=true)",
        ).json()
        check(client.get(f"/api/v1/dossiers/{dossier['id']}/download", headers=eng_h), 403, "RBAC: engineer download dossier -> 403")
        r_dl = check(client.get(f"/api/v1/dossiers/{dossier['id']}/download", headers=rev_h), 200, "RBAC: reviewer download dossier -> 200")

        with zipfile.ZipFile(io.BytesIO(r_dl.content), "r") as zf:
            names = zf.namelist()
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            assert [e["id"] for e in manifest["evidences"]] == [ev1["id"]], "У manifest.json мають бути лише approved докази!"
            assert [d["id"] for d in manifest["document_versions"]] == [doc2["id"]], "У manifest.json мають бути лише approved документи!"
            assert all(a["document_version_id"] != doc1["id"] for a in manifest["approvals"]), "Рішення по superseded doc1 не має потрапляти!"
            assert manifest["excluded_unapproved"]["evidences_pending"] == 1
            assert manifest["excluded_unapproved"]["evidences_superseded"] == 1
            assert manifest["excluded_unapproved"]["documents_superseded"] == 1
            assert any(n.startswith(f"evidences/{ev1['id']}_") for n in names)
            assert not any(n.startswith(f"evidences/{ev2['id']}_") for n in names)
            assert not any(n.startswith(f"evidences/{ev2b['id']}_") for n in names)
            assert any(n.startswith("documents/protocol_v2_") for n in names)
            assert not any(n.startswith("documents/protocol_v1_") for n in names)
        print("[OK]   BR-9: manifest.json і ZIP містять ТІЛЬКИ схвалені матеріали")

        # 6. BR-11 (GDPR)
        new_name = f"Updated GDPR {tag}"
        check(client.patch("/api/v1/users/me", headers=gdpr_h, json={"full_name": new_name}), 200, "BR-11: PATCH /users/me")
        my_data = check(client.get("/api/v1/users/me/data", headers=gdpr_h), 200, "BR-11: GET /users/me/data").json()
        assert my_data["user"]["full_name"] == new_name
        assert "hashed_password" not in json.dumps(my_data)
        assert any(a["action"] == "user.self_update" for a in my_data["audit_log"])

        check(client.post(f"/api/v1/admin/users/{admin_me['id']}/anonymize", headers=admin_h), 409, "BR-11: самознеособлення admin -> 409")
        anon = check(client.post(f"/api/v1/admin/users/{gdpr_u['id']}/anonymize", headers=admin_h), 200, "BR-11: anonymize gdpr user").json()
        assert anon["email"] == f"anonymized-{gdpr_u['id']}@deleted.invalid"
        assert anon["is_active"] is False
        check(client.post(f"/api/v1/admin/users/{gdpr_u['id']}/anonymize", headers=admin_h), 409, "BR-11: повторне anonymize -> 409")
        check(client.patch(f"/api/v1/admin/users/{gdpr_u['id']}/status", headers=admin_h, json={"is_active": True}), 409, "BR-11: активація знеособленого -> 409")
        check(client.post(f"/api/v1/admin/users/{gdpr_u['id']}/reset-password", headers=admin_h, json={"new_password": "NewPassword123!"}), 409, "BR-11: reset-password знеособленого -> 409")
        check(client.post(LOGIN_PATH, data={"username": gdpr_u["email"], "password": TEST_PWD}), (401, 403), "BR-11: вхід старим email -> 401/403")
        check(client.post(LOGIN_PATH, data={"username": anon["email"], "password": TEST_PWD}), (401, 403), "BR-11: вхід знеособленим email -> 401/403")

        # 7. audit_logs + /admin/stats
        check(client.get("/api/v1/admin/audit-log", headers=eng_h), 403, "RBAC: engineer GET /admin/audit-log -> 403")
        logs = check(client.get("/api/v1/admin/audit-log?limit=200", headers=admin_h), 200, "GET /admin/audit-log").json()
        actions = {row["action"] for row in logs}
        expected_actions = {
            "user.create",
            "user.self_update",
            "user.data_export",
            "admin.user_anonymize",
            "product.create",
            "checklist.create",
            "protocol.create",
            "measurement.create",
            "measurement.sign",
            "evidence.upload",
            "document_version.upload",
            "approval.create",
            "dossier.generate",
            "backup.export",
        }
        missing = expected_actions - actions
        assert not missing, f"Відсутні дії в audit_logs: {missing}"
        print("[OK]   audit_logs: зафіксовані всі ключові дії")

        stats = check(client.get("/api/v1/admin/stats", headers=admin_h), 200, "GET /admin/stats").json()
        assert stats["audit_logs_total"] >= len(expected_actions)
        print(f"[OK]   /admin/stats: audit_logs_total = {stats['audit_logs_total']}")

        # 8. BR-12: пошкоджений файл -> 400, двофазне відновлення mid_backup (replaces_evidence_id), потім повернення initial_backup
        check(
            client.post("/api/v1/admin/import", headers=admin_h, files={"file": ("bad.enc", b"broken-data", "application/octet-stream")}),
            400,
            "BR-12: битий бекап -> 400",
        )
        r_mid_exp = check(client.get("/api/v1/admin/export", headers=admin_h), 200, "BR-12: проміжний /admin/export")
        r_mid_imp = check(
            client.post("/api/v1/admin/import", headers=admin_h, files={"file": ("mid.zip.enc", r_mid_exp.content, "application/octet-stream")}),
            200,
            "BR-12: імпорт проміжного бекапу (перевірка replaces_evidence_id)",
        ).json()
        assert r_mid_imp["status"] == "restored"
        ev2b_after = check(client.get(f"/api/v1/evidences/{ev2b['id']}", headers=admin_h), 200, "BR-12: перевірка ev2b після імпорту").json()
        assert ev2b_after["replaces_evidence_id"] == ev2["id"], "Зв'язок replaces_evidence_id загубився!"

        r_restore = check(
            client.post("/api/v1/admin/import", headers=admin_h, files={"file": ("initial.zip.enc", initial_backup, "application/octet-stream")}),
            200,
            "BR-12: повернення початкового бекапу",
        ).json()
        assert r_restore["plain_sha256"] == initial_plain_sha
        users_after = check(client.get("/api/v1/admin/users", headers=admin_h), 200, "Перевірка списку користувачів після відкату").json()
        assert all(u["email"] != eng_u["email"] for u in users_after), "Тимчасові користувачі не видалилися при restore!"
        import_logs = check(client.get("/api/v1/admin/audit-log?action=backup.import", headers=admin_h), 200, "BR-12: перевірка запису backup.import").json()
        assert len(import_logs) >= 1

        print("\n=== ВСІ ПЕРЕВІРКИ ЛР №3 ПРОЙШЛИ УСПІШНО (БД повернено до початкового стану) ===")


if __name__ == "__main__":
    main()
