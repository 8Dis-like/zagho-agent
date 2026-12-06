import json
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest import TestCase

from habit_agent.config import AgentSettings, EnrichmentConfig, default_resource_types, example_configuration
from habit_agent.domain import LprmCell
from habit_agent.enrichment import ContentFetchError, LinkMetadata, SafeLinkFetcher
from habit_agent.service import HabitAgent


class RecordingFetcher:
    def __init__(self, metadata=None, error=None):
        self.metadata = metadata or LinkMetadata(
            title="A research note",
            description="Research paper and methods",
            source_domain="allowed.example",
        )
        self.error = error
        self.urls = []

    def fetch(self, url):
        self.urls.append(url)
        if self.error:
            raise self.error
        return self.metadata


class EnrichmentTests(TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        root = Path(self.tempdir.name)
        payload = example_configuration()
        payload["database_path"] = "journal.sqlite3"
        payload["enrichment"]["enabled"] = True
        payload["enrichment"]["allowed_hosts"] = ["allowed.example"]
        payload["enrichment"]["max_items_per_run"] = 5
        payload["enrichment"]["max_items_per_day"] = 10
        config_path = root / "config.json"
        config_path.write_text(json.dumps(payload), encoding="utf-8")
        self.settings = AgentSettings.load(config_path)
        self.agent = HabitAgent(self.settings)
        self.now = datetime(2026, 12, 5, 9, 0, tzinfo=self.agent.timezone)

    def tearDown(self):
        self.agent.store.close()
        self.tempdir.cleanup()

    def add_cell(self, source_key, text, url, content_hash="hash-one"):
        cell = LprmCell(
            source_key=source_key,
            sheet_id="december",
            cell="C5",
            local_date="2026-12-05",
            display_text=text,
            url=url,
            content_hash=content_hash,
        )
        self.agent.store.reconcile_lprm_cells(
            source="private-lprm",
            sheet_id="december",
            cells=(cell,),
            destination="fake-sheet",
            observed_at=self.now,
        )
        return cell

    def test_link_enrichment_is_a_resource_type_not_an_activity_category(self):
        self.add_cell("private-lprm:december!C5", "Useful source", "https://allowed.example/item")
        fetcher = RecordingFetcher()

        result = self.agent.enrich_lprm_links(fetcher=fetcher)
        summary = self.agent.store.lprm_link_enrichment_summary(
            classifier_version=self.settings.enrichment.classifier_version,
            now=datetime.now(self.agent.timezone),
        )

        self.assertEqual(result.classified, 1)
        self.assertEqual(fetcher.urls, ["https://allowed.example/item"])
        self.assertEqual(summary[0].resource_type, "paper")
        self.assertEqual(summary[0].color, "#4F46E5")
        self.assertNotIn(summary[0].resource_type, {"reading", "watching", "listening"})

    def test_empty_allowlist_performs_no_fetch_and_records_a_blocked_result(self):
        payload = example_configuration()
        payload["database_path"] = "second.sqlite3"
        payload["enrichment"]["enabled"] = True
        payload["enrichment"]["allowed_hosts"] = []
        path = Path(self.tempdir.name) / "empty-allowlist.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        second = HabitAgent(AgentSettings.load(path))
        try:
            cell = LprmCell(
                source_key="private-lprm:december!D5",
                sheet_id="december",
                cell="D5",
                local_date="2026-12-05",
                display_text="Private material",
                url="https://unknown.example/item",
                content_hash="hash-two",
            )
            second.store.reconcile_lprm_cells(
                source="private-lprm",
                sheet_id="december",
                cells=(cell,),
                destination="fake-sheet",
                observed_at=self.now,
            )
            fetcher = RecordingFetcher()
            result = second.enrich_lprm_links(fetcher=fetcher)
            summary = second.store.lprm_link_enrichment_summary(
                classifier_version=second.settings.enrichment.classifier_version,
                now=datetime.now(second.timezone),
            )

            self.assertEqual(fetcher.urls, [])
            self.assertEqual(result.blocked, 1)
            self.assertEqual(summary[0].status, "blocked")
        finally:
            second.store.close()

    def test_change_or_removal_erases_derived_label(self):
        original = self.add_cell("private-lprm:december!C5", "Useful source", "https://allowed.example/item")
        self.agent.enrich_lprm_links(fetcher=RecordingFetcher())
        self.assertEqual(
            len(
                self.agent.store.lprm_link_enrichment_summary(
                    classifier_version=self.settings.enrichment.classifier_version,
                    now=datetime.now(self.agent.timezone),
                )
            ),
            1,
        )

        changed = LprmCell(
            source_key=original.source_key,
            sheet_id=original.sheet_id,
            cell=original.cell,
            local_date=original.local_date,
            display_text="Changed private source",
            url="https://allowed.example/changed",
            content_hash="hash-changed",
        )
        self.agent.store.reconcile_lprm_cells(
            source="private-lprm",
            sheet_id="december",
            cells=(changed,),
            destination="fake-sheet",
            observed_at=self.now + timedelta(minutes=1),
        )
        self.assertEqual(
            self.agent.store.lprm_link_enrichment_summary(
                classifier_version=self.settings.enrichment.classifier_version,
                now=datetime.now(self.agent.timezone),
            ),
            [],
        )
        self.agent.store.reconcile_lprm_cells(
            source="private-lprm",
            sheet_id="december",
            cells=(),
            destination="fake-sheet",
            observed_at=self.now + timedelta(minutes=2),
        )
        self.assertEqual(
            self.agent.store.lprm_link_enrichment_summary(
                classifier_version=self.settings.enrichment.classifier_version,
                now=datetime.now(self.agent.timezone),
            ),
            [],
        )

    def test_derived_summary_does_not_expose_private_title_or_url(self):
        secret_title = "VERY PRIVATE MATERIAL TITLE"
        secret_url = "https://allowed.example/private-token"
        self.add_cell("private-lprm:december!C5", secret_title, secret_url)
        self.agent.enrich_lprm_links(fetcher=RecordingFetcher())
        summary = self.agent.store.lprm_link_enrichment_summary(
            classifier_version=self.settings.enrichment.classifier_version,
            now=datetime.now(self.agent.timezone),
        )
        rendered = repr(summary)
        self.assertNotIn(secret_title, rendered)
        self.assertNotIn(secret_url, rendered)
        self.assertNotIn("allowed.example", rendered)

    def test_targeted_purge_requeues_only_blocked_entries(self):
        payload = example_configuration()
        payload["database_path"] = "third.sqlite3"
        payload["enrichment"]["enabled"] = True
        payload["enrichment"]["allowed_hosts"] = []
        path = Path(self.tempdir.name) / "blocked-purge.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        third = HabitAgent(AgentSettings.load(path))
        try:
            cell = LprmCell(
                source_key="private-lprm:december!E5",
                sheet_id="december",
                cell="E5",
                local_date="2026-12-05",
                display_text="Private material",
                url="https://unknown.example/item",
                content_hash="hash-three",
            )
            third.store.reconcile_lprm_cells(
                source="private-lprm",
                sheet_id="december",
                cells=(cell,),
                destination="fake-sheet",
                observed_at=self.now,
            )
            third.enrich_lprm_links(fetcher=RecordingFetcher())
            self.assertEqual(third.purge_lprm_link_enrichments(blocked_only=True), 1)
            self.assertEqual(
                third.store.pending_lprm_link_enrichment_count(
                    classifier_version=third.settings.enrichment.classifier_version,
                    now=datetime.now(third.timezone),
                ),
                1,
            )
        finally:
            third.store.close()


class SafeLinkFetcherTests(TestCase):
    def settings(self, allowed_hosts=("allowed.example",)):
        return EnrichmentConfig(
            enabled=True,
            max_items_per_run=5,
            max_items_per_day=20,
            fetch_timeout_seconds=5,
            max_response_bytes=262144,
            retry_delay_seconds=86400,
            retention_days=30,
            allowed_hosts=allowed_hosts,
            resource_types=default_resource_types(),
            classifier_version="resource-type-v1",
            user_agent="test-agent",
        )

    @staticmethod
    def public_resolver(_host, _port, **_kwargs):
        return [(None, None, None, None, ("8.8.8.8", 443))]

    def test_rejects_unsafe_urls_before_dns_or_network(self):
        calls = []

        def resolver(*args, **kwargs):
            calls.append((args, kwargs))
            return self.public_resolver(*args, **kwargs)

        fetcher = SafeLinkFetcher(self.settings(), resolver=resolver)
        for url, code in (
            ("http://allowed.example/", "https_required"),
            ("https://127.0.0.1/", "ip_literal_host"),
            ("https://allowed.example/?share=secret", "query_url_blocked"),
            ("https://user:secret@allowed.example/", "credentialed_url"),
            ("https://allowed.example:8443/", "nonstandard_port"),
            ("https://private.example/", "host_not_allowlisted"),
        ):
            with self.assertRaisesRegex(ContentFetchError, code):
                fetcher._validated_target(url)
        self.assertEqual(calls, [])

    def test_rejects_a_mixed_public_private_dns_answer(self):
        def mixed_resolver(_host, _port, **_kwargs):
            return [
                (None, None, None, None, ("8.8.8.8", 443)),
                (None, None, None, None, ("10.0.0.1", 443)),
            ]

        fetcher = SafeLinkFetcher(self.settings(), resolver=mixed_resolver)
        with self.assertRaisesRegex(ContentFetchError, "private_host"):
            fetcher._validated_target("https://allowed.example/path")

    def test_accepts_only_an_exact_allowlisted_public_https_hostname(self):
        fetcher = SafeLinkFetcher(self.settings(), resolver=self.public_resolver)
        parsed, address = fetcher._validated_target("https://allowed.example/path")
        self.assertEqual(parsed.hostname, "allowed.example")
        self.assertEqual(address, "8.8.8.8")
        with self.assertRaisesRegex(ContentFetchError, "host_not_allowlisted"):
            fetcher._validated_target("https://sub.allowed.example/path")
