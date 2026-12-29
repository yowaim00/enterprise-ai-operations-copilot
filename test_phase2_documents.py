import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from redis import RedisError

import document_service
import main
from access import Principal, current_user
from session_store import SessionStore


class Phase2DocumentsTest(unittest.TestCase):
    def tearDown(self):
        main.app.dependency_overrides.clear()

    def test_clean_filename_blocks_traversal_and_bad_extensions(self):
        self.assertEqual(document_service.clean_filename(r"C:\fakepath\guide.md"), "guide.md")
        self.assertEqual(document_service.clean_filename("/tmp/notes.txt"), "notes.txt")
        self.assertEqual(document_service.clean_filename("expense_policy.pdf"), "expense_policy.pdf")

        for bad in ("../evil.md", "evil.exe", "a/b.md", ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                document_service.clean_filename(bad, allow_strip=False)

    def test_extract_sections_supports_md_and_txt(self):
        pages, md_sections = document_service.extract_sections_from_bytes(
            "handbook.md",
            b"# Handbook\n\n## Remote Work\nTwo days remote.\n\n## Core Hours\n10am to 4pm.\n",
        )
        self.assertEqual(pages, 1)
        self.assertEqual([s.section for s in md_sections], ["Remote Work", "Core Hours"])

        pages, txt_sections = document_service.extract_sections_from_bytes(
            "notice.txt",
            b"Office Hours\nOpen Monday through Friday.\n",
        )
        self.assertEqual(pages, 1)
        self.assertEqual(len(txt_sections), 1)
        self.assertEqual(txt_sections[0].section, "Office Hours")
        self.assertIn("Monday through Friday", txt_sections[0].text)

    def test_ingest_deduplicates_unchanged_and_rejects_empty_or_oversized(self):
        data = b"## Test Policy\nSample rule.\n"
        conn = MagicMock()
        checksum = document_service._compute_checksum(data)
        conn.execute.return_value.fetchone.return_value = (checksum, 1, 1)

        unchanged = document_service.ingest_document_bytes(
            "test.md",
            data,
            "admin",
            connection=conn,
            embed_fn=lambda _text: [0.1] * 768,
        )
        self.assertEqual(unchanged["status"], "unchanged")
        self.assertFalse(
            any("INSERT INTO public.policy_sections" in str(c.args[0]) for c in conn.execute.call_args_list)
        )

        with self.assertRaises(ValueError):
            document_service.ingest_document_bytes("empty.txt", b"", "admin", connection=conn)
        with self.assertRaises(ValueError):
            document_service.ingest_document_bytes(
                "huge.txt", b"x" * (document_service.MAX_UPLOAD_BYTES + 1), "admin", connection=conn
            )

    def test_docs_connection_fails_closed_when_unconfigured(self):
        with patch.dict("os.environ", {"DOCS_DB_PASSWORD": ""}, clear=False):
            with self.assertRaises(document_service.DocumentManagementDisabled):
                with document_service.docs_connection():
                    pass

    def test_invalidate_answer_cache(self):
        store = SessionStore()
        client = MagicMock()
        client.scan_iter.return_value = ["ops:cache:a:1", "ops:cache:b:2"]
        client.delete.return_value = 2
        store.client = client

        self.assertEqual(store.invalidate_answer_cache(), 2)
        client.scan_iter.assert_called_once_with("ops:cache:*", count=500)
        client.delete.assert_called_once_with("ops:cache:a:1", "ops:cache:b:2")

        client.scan_iter.side_effect = RedisError("down")
        self.assertEqual(store.invalidate_answer_cache(), 0)

    def test_document_endpoints_rbac_cache_invalidation_and_404(self):
        client = TestClient(main.app)

        # Analyst cannot upload or delete, but can list.
        main.app.dependency_overrides[current_user] = lambda: Principal(username="analyst", role="analyst")
        self.assertEqual(
            client.post("/documents", files={"file": ("x.md", b"## H\nBody\n", "text/markdown")}).status_code,
            403,
        )
        self.assertEqual(client.delete("/documents/x.md").status_code, 403)
        with patch("main.document_service.list_documents", return_value=[{"document": "leave_policy.md"}]):
            self.assertEqual(client.get("/documents").status_code, 200)

        # Admin upload invalidates cache when ingested.
        main.app.dependency_overrides[current_user] = lambda: Principal(username="admin", role="admin")
        fake_store = MagicMock()
        with (
            patch("main.SessionStore", return_value=fake_store),
            patch(
                "main.document_service.ingest_document_bytes",
                return_value={"document": "remote.md", "status": "ingested", "num_pages": 1, "num_sections": 1},
            ),
        ):
            resp = client.post("/documents", files={"file": ("remote.md", b"## Remote\nAllowed.\n", "text/markdown")})
        self.assertEqual(resp.status_code, 201)
        fake_store.invalidate_answer_cache.assert_called_once()

        # Unchanged upload skips cache invalidation.
        fake_store = MagicMock()
        with (
            patch("main.SessionStore", return_value=fake_store),
            patch(
                "main.document_service.ingest_document_bytes",
                return_value={"document": "remote.md", "status": "unchanged", "num_pages": 1, "num_sections": 1},
            ),
        ):
            resp = client.post("/documents", files={"file": ("remote.md", b"## Remote\nAllowed.\n", "text/markdown")})
        self.assertEqual(resp.status_code, 201)
        fake_store.invalidate_answer_cache.assert_not_called()

        # Delete returns 204 and invalidates cache; missing returns 404.
        fake_store = MagicMock()
        with (
            patch("main.SessionStore", return_value=fake_store),
            patch("main.document_service.delete_document", return_value=True),
        ):
            self.assertEqual(client.delete("/documents/remote.md").status_code, 204)
        fake_store.invalidate_answer_cache.assert_called_once()

        with patch("main.document_service.delete_document", return_value=False):
            self.assertEqual(client.delete("/documents/missing.md").status_code, 404)

        with patch(
            "main.document_service.ingest_document_bytes",
            side_effect=document_service.DocumentManagementDisabled("disabled"),
        ):
            self.assertEqual(
                client.post("/documents", files={"file": ("remote.md", b"## Remote\nBody\n", "text/markdown")}).status_code,
                503,
            )
