# Django
from django.conf import settings
from django.db import connection, reset_queries
from django.test.utils import override_settings
from django.utils import timezone
from django.utils.http import http_date
from rest_framework import status

# Standard Library
import json
from datetime import timedelta

# Third Party
import pytest

# DocumentCloud
from documentcloud.common import path
from documentcloud.core.tests import run_commit_hooks
from documentcloud.documents.cache import CACHE_TIERS, tiered_cache_control
from documentcloud.documents.choices import Access, Status
from documentcloud.documents.models import Document, DocumentError, Note, Section
from documentcloud.documents.serializers import (
    DocumentSerializer,
    NoteSerializer,
    SectionSerializer,
)
from documentcloud.documents.tests.factories import (
    DocumentErrorFactory,
    DocumentFactory,
    EntityDateFactory,
    EntityOccurrenceFactory,
    LegacyEntityFactory,
    NoteFactory,
    SectionFactory,
)
from documentcloud.organizations.serializers import OrganizationSerializer
from documentcloud.organizations.tests.factories import ProfessionalOrganizationFactory
from documentcloud.projects.models import ProjectMembership
from documentcloud.projects.tests.factories import ProjectFactory
from documentcloud.users.models import User
from documentcloud.users.serializers import UserSerializer
from documentcloud.users.tests.factories import UserFactory

# pylint: disable=too-many-lines, too-many-public-methods


@pytest.mark.django_db()
class TestDocumentAPI:
    def test_list(self, client):
        """List documents"""
        size = 10
        DocumentFactory.create_batch(size)
        response = client.get("/api/documents/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert len(response_json["results"]) == size
        # document list should never be cached
        assert "no-cache" in response["Cache-Control"]
        assert "public" not in response["Cache-Control"]
        assert "max-age" not in response["Cache-Control"]

    def test_list_filter_user(self, client, user):
        """List a subset of documents"""
        size = 5
        client.force_authenticate(user=user)
        DocumentFactory.create_batch(size)
        DocumentFactory.create_batch(size, user=user)
        response = client.get("/api/documents/", {"user": user.pk})
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert len(response_json["results"]) == size

    def test_list_filter_status(self, client, user):
        """List a subset of documents"""
        size = 5
        client.force_authenticate(user=user)
        DocumentFactory.create_batch(size, user=user, status=Status.success)
        DocumentFactory.create_batch(size, user=user, status=Status.error)
        response = client.get("/api/documents/", {"status": "success"})
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert len(response_json["results"]) == size

    def test_list_filter_multi_status(self, client, user):
        """List a subset of documents from multiple statuses"""
        size = 5
        client.force_authenticate(user=user)
        DocumentFactory.create_batch(size, user=user, status=Status.success)
        DocumentFactory.create_batch(size, user=user, status=Status.pending)
        DocumentFactory.create_batch(size, user=user, status=Status.error)

        response = client.get("/api/documents/", {"status": ["success", "pending"]})
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert len(response_json["results"]) == 2 * size

        response = client.get("/api/documents/", {"status": "success,pending"})
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert len(response_json["results"]) == 2 * size

    def test_list_filter_bad_status(self, client, user):
        """Error if give bad value for status"""
        size = 5
        client.force_authenticate(user=user)
        DocumentFactory.create_batch(size, user=user, status=Status.success)
        DocumentFactory.create_batch(size, user=user, status=Status.error)
        response = client.get("/api/documents/", {"status": "good"})
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_list_presigned_url_field(self, client):
        """List documents"""
        DocumentFactory(status=Status.nofile)
        DocumentFactory(status=Status.success)
        response = client.get("/api/documents/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        for doc_json in response_json["results"]:
            assert "presigned_url" not in doc_json

    @pytest.mark.parametrize(
        "expand", ["", "~all", ("user.organization,organization,projects,sections")]
    )
    @override_settings(DEBUG=True)
    def test_list_queries(self, client, expand):
        """Queries should be constant"""
        small_size = 1
        documents = DocumentFactory.create_batch(small_size)
        ProjectFactory.create_batch(small_size, documents=documents)
        for document in documents:
            NoteFactory.create_batch(small_size, document=document)
            SectionFactory.create_batch(small_size, document=document)
        reset_queries()
        client.get(f"/api/documents/?expand={expand}")
        num_queries = len(connection.queries)

        size = 10
        documents = DocumentFactory.create_batch(size)
        ProjectFactory.create_batch(size, documents=documents)
        for document in documents:
            NoteFactory.create_batch(size, document=document)
            SectionFactory.create_batch(size, document=document)
        reset_queries()
        response = client.get(f"/api/documents/?expand={expand}")
        assert num_queries == len(connection.queries)
        assert len(response.json()["results"]) == size + small_size

    def test_list_auth(self, client, user):
        """List documents while authed with expand"""
        client.force_authenticate(user=user)
        size = 10
        DocumentFactory.create_batch(size)
        response = client.get("/api/documents/", {"expand": "user,organization"})
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert len(response_json["results"]) == size
        # document list should never be cached
        assert "no-cache" in response["Cache-Control"]
        assert "public" not in response["Cache-Control"]
        assert "max-age" not in response["Cache-Control"]

    def test_create_file_url(self, client, user):
        """Upload a document with a file and a title"""
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/",
            {"title": "Test", "file_url": "http://www.example.com/test.pdf"},
        )
        assert response.status_code == status.HTTP_201_CREATED
        response_json = response.json()
        assert Document.objects.filter(pk=response_json["id"]).exists()
        assert "presigned_url" not in response_json

    @override_settings(ENABLE_FILE_URL=False)
    def test_create_file_url_disabled(self, client, user):
        """Documents may not be uploaded by URL when it is disabled"""
        client.force_authenticate(user=user)
        data = {"title": "Test", "file_url": "https://cdn.example.com/test.pdf"}
        for body in [data, [data]]:
            response = client.post("/api/documents/", body, format="json")
            assert response.status_code == status.HTTP_400_BAD_REQUEST

    @override_settings(FILE_URL_ALLOWED_PREFIXES=["https://cdn.example.com/"])
    def test_create_file_url_not_allowed(self, client, user):
        """Other URLs are refused when a list of allowed URLs is set"""
        client.force_authenticate(user=user)
        for url in ["http://127.0.0.1/", "https://cdn.example.com.evil.com/a.pdf"]:
            data = {"title": "Test", "file_url": url}
            for body in [data, [data]]:
                response = client.post("/api/documents/", body, format="json")
                assert response.status_code == status.HTTP_400_BAD_REQUEST

    @override_settings(FILE_URL_ALLOWED_PREFIXES=["https://cdn.example.com/"])
    def test_create_file_url_allowed(self, client, user):
        """Allowed URLs can still be used"""
        client.force_authenticate(user=user)
        data = {"title": "Test", "file_url": "https://cdn.example.com/test.pdf"}
        response = client.post("/api/documents/", data, format="json")
        assert response.status_code == status.HTTP_201_CREATED

    def test_create_file_url_bad_ocr_engine(self, client, user):
        """Non-premium user cannot set ocr engine to textract"""
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/",
            {
                "title": "Test",
                "file_url": "http://www.example.com/test.pdf",
                "ocr_engine": "textract",
            },
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_create_file_url_good_ocr_engine(self, client, user):
        """Non-premium user can set ocr engine to tess4"""
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/",
            {
                "title": "Test",
                "file_url": "http://www.example.com/test.pdf",
                "ocr_engine": "tess4",
            },
        )
        assert response.status_code == status.HTTP_201_CREATED
        response_json = response.json()
        assert Document.objects.filter(pk=response_json["id"]).exists()

    def test_create_file_url_bad_ocr_engine_language(self, client):
        """Textract can only be used with supported languages"""
        org = ProfessionalOrganizationFactory()
        user = UserFactory(organizations=[org])
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/",
            {
                "title": "Test",
                "file_url": "http://www.example.com/test.pdf",
                "ocr_engine": "textract",
                "language": "ara",
            },
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_create_direct(self, client, user):
        """Create a document and upload the file directly"""
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/",
            {"title": "Test", "data": {"tag": ["good"]}},
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED
        response_json = response.json()
        assert Document.objects.filter(pk=response_json["id"]).exists()
        assert "presigned_url" in response_json

    def test_create_project(self, client, project):
        """Create a document in a project"""
        client.force_authenticate(user=project.user)
        response = client.post(
            "/api/documents/",
            {"title": "Test", "projects": [project.pk]},
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED
        response_json = response.json()
        assert ProjectMembership.objects.filter(
            document_id=response_json["id"], project=project, edit_access=True
        ).exists()

    def test_create_public(self, client, user):
        """Create a public document when you are a verified journalist"""
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/", {"title": "Test", "access": "public"}, format="json"
        )
        assert response.status_code == status.HTTP_201_CREATED

    def test_create_bad_no_user(self, client):
        """Must be logged in to create a document"""
        response = client.post(
            "/api/documents/",
            {"title": "Test", "file_url": "http://www.example.com/test.pdf"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_create_bad_id(self, client, user):
        """Create a document and set an ID"""
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/", {"title": "Test", "id": 999}, format="json"
        )
        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["id"] != 999

    def test_create_bad_public(self, client):
        """Create a document when you are not a verified journalist"""
        user = UserFactory(membership__organization__verified_journalist=False)
        client.force_authenticate(user=user)
        response = client.post("/api/documents/", {"title": "Test"}, format="json")
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_create_bad_data(self, client, user):
        """Data keys must be alphanumeric"""
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/",
            {"title": "Test", "data": {"bad key?": ["foo"]}},
            format="json",
        )
        # this check is currently disabled
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_create_trim_data(self, client, user):
        """Data values are trimmed"""
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/",
            {"title": "Test", "data": {"key": [" value "]}},
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED
        response_json = response.json()
        assert response_json["data"] == {"key": ["value"]}

    def test_create_bad_ocr_engine(self, client, user):
        """OCR engine may only be set if file_url is set"""
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/",
            {"title": "Test", "ocr_engine": "tess4"},
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_bulk_create(self, client, user, django_assert_num_queries):
        """Create multiple documents"""
        client.force_authenticate(user=user)
        with django_assert_num_queries(13):
            response = client.post(
                "/api/documents/",
                [{"title": "Test 1"}, {"title": "Test 2"}, {"title": "Test 3"}],
                format="json",
            )
        assert response.status_code == status.HTTP_201_CREATED
        assert (
            Document.objects.filter(pk__in=[d["id"] for d in response.json()]).count()
            == 3
        )

    def test_bulk_create_excess(self, client, user):
        """Attempt to create too many documents"""
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/",
            [{"title": f"Test {i}"} for i in range(settings.REST_BULK_LIMIT + 1)],
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_retrieve(self, client, document):
        """Test retrieving a document"""
        response = client.get(f"/api/documents/{document.pk}/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        serializer = DocumentSerializer(document)
        assert response_json == serializer.data
        assert response_json["access"] == "public"
        assert "presigned_url" not in response_json
        # public document retrieves should be cached, at the tier this
        # document's age maps to - see the tier tests below
        assert "public" in response["Cache-Control"]
        assert response["Cache-Control"] == tiered_cache_control(document.updated_at)
        assert "private" not in response["Cache-Control"]
        assert "no-cache" not in response["Cache-Control"]
        # anonymous reads don't vary on cookie - the cookie value doesn't
        # change the response, so it shouldn't fragment the CDN cache
        assert "Cookie" not in response["Vary"]

    def test_retrieve_auth(self, client, document):
        """Test retrieving a document"""
        client.force_authenticate(user=document.user)
        response = client.get(f"/api/documents/{document.pk}/")
        assert response.status_code == status.HTTP_200_OK
        # authenticated document retrieves should not be cached
        assert "private" in response["Cache-Control"]
        assert "no-cache" in response["Cache-Control"]
        assert "public" not in response["Cache-Control"]
        assert "max-age" not in response["Cache-Control"]
        # the authenticated branch still varies per user
        assert "Cookie" in response["Vary"]

    def test_retrieve_cache_tag(self, client, document):
        """The retrieve response is tagged `doc-{id}` so one tag purge clears
        the bare URL and every `?expand=`/`Origin` variant at once."""
        response = client.get(f"/api/documents/{document.pk}/")
        assert response.status_code == status.HTTP_200_OK
        assert response["Cache-Tag"] == f"doc-{document.pk}"

    def test_retrieve_not_modified_cache_tag(self, client, document):
        """The `304` branch carries the Cache-Tag too, so a conditional hit is
        still purgeable."""
        last_modified = http_date(int(document.updated_at.timestamp()))
        response = client.get(
            f"/api/documents/{document.pk}/", HTTP_IF_MODIFIED_SINCE=last_modified
        )
        assert response.status_code == status.HTTP_304_NOT_MODIFIED
        assert response["Cache-Tag"] == f"doc-{document.pk}"

    def test_retrieve_last_modified(self, client, document):
        """Retrieving a document should send a real Last-Modified header
        derived from the document's updated_at, not the response time"""
        response = client.get(f"/api/documents/{document.pk}/")
        assert response.status_code == status.HTTP_200_OK
        assert response["Last-Modified"] == http_date(document.updated_at.timestamp())

    def test_retrieve_not_modified(self, client, document):
        """A conditional GET with a current If-Modified-Since should return
        304 with no body"""
        response = client.get(
            f"/api/documents/{document.pk}/",
            HTTP_IF_MODIFIED_SINCE=http_date(document.updated_at.timestamp()),
        )
        assert response.status_code == status.HTTP_304_NOT_MODIFIED
        assert not response.content

    def test_retrieve_modified_since_stale(self, client, document):
        """A conditional GET with an If-Modified-Since older than the
        document's last edit should return 200 with the full body"""
        stale = document.updated_at - timedelta(days=1)
        response = client.get(
            f"/api/documents/{document.pk}/",
            HTTP_IF_MODIFIED_SINCE=http_date(stale.timestamp()),
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.content

    def test_retrieve_expand_notes_last_modified(self, client, document):
        """When notes are expanded, Last-Modified reflects the newest note -
        editing a note does not bump the document's own updated_at"""
        note = NoteFactory.create(document=document, access=Access.public)
        assert note.updated_at > document.updated_at
        response = client.get(f"/api/documents/{document.pk}/", {"expand": "notes"})
        assert response.status_code == status.HTTP_200_OK
        assert response["Last-Modified"] == http_date(note.updated_at.timestamp())

    def test_retrieve_expand_notes_not_modified(self, client, document):
        """A conditional GET with expanded notes returns 304 when nothing has
        changed since the newest of the document and its notes"""
        note = NoteFactory.create(document=document, access=Access.public)
        latest = max(document.updated_at, note.updated_at)
        response = client.get(
            f"/api/documents/{document.pk}/",
            {"expand": "notes"},
            HTTP_IF_MODIFIED_SINCE=http_date(latest.timestamp()),
        )
        assert response.status_code == status.HTTP_304_NOT_MODIFIED

    def test_retrieve_expand_sections_last_modified(self, client, document):
        """When sections are expanded, Last-Modified reflects the newest
        section - editing a section does not bump the document's updated_at"""
        section = SectionFactory.create(document=document)
        assert section.updated_at > document.updated_at
        response = client.get(f"/api/documents/{document.pk}/", {"expand": "sections"})
        assert response.status_code == status.HTTP_200_OK
        assert response["Last-Modified"] == http_date(section.updated_at.timestamp())

    def test_retrieve_expand_organization_last_modified(self, client, document):
        """Expanding the organization (now timestamped) enables conditional
        caching rather than disabling it"""
        response = client.get(
            f"/api/documents/{document.pk}/", {"expand": "organization"}
        )
        assert response.status_code == status.HTTP_200_OK
        latest = max(document.updated_at, document.organization.updated_at)
        assert response["Last-Modified"] == http_date(latest.timestamp())

    def test_retrieve_expand_nested_no_conditional(self, client, document):
        """A nested expansion (notes.user) serializes related fields we can't
        cheaply track, so conditional caching is disabled to avoid a stale 304"""
        NoteFactory.create(document=document, access=Access.public)
        response = client.get(
            f"/api/documents/{document.pk}/", {"expand": "notes.user"}
        )
        assert response.status_code == status.HTTP_200_OK
        assert "Last-Modified" not in response
        # even a matching If-Modified-Since must still return the full body
        response = client.get(
            f"/api/documents/{document.pk}/",
            {"expand": "notes.user"},
            HTTP_IF_MODIFIED_SINCE=http_date(document.updated_at.timestamp()),
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.content

    def test_retrieve_expand_all_no_conditional(self, client, document):
        """Expanding ~all serializes deeply nested content, so conditional
        caching is disabled"""
        response = client.get(f"/api/documents/{document.pk}/", {"expand": "~all"})
        assert response.status_code == status.HTTP_200_OK
        assert "Last-Modified" not in response

    # --- age-based TTL tiers, see `documents.cache.CACHE_TIERS` ---

    @staticmethod
    def _backdate(document, age):
        """Age a document's `updated_at` by `age` without touching any other
        field.

        A queryset `.update()` rather than `.save()` deliberately:
        `AutoLastModifiedField` would overwrite `updated_at` with now on save,
        which is exactly what we're trying to move.
        """
        Document.objects.filter(pk=document.pk).update(updated_at=timezone.now() - age)
        document.refresh_from_db()
        return document

    @staticmethod
    def _ancient():
        """An age comfortably past the last configured boundary.

        Derived from `CACHE_TIERS` rather than written as a fixed number of
        years, so these tests keep landing in the oldest tier when the table
        is retuned - which is the only thing they need from the age.
        """
        return CACHE_TIERS[-1][0] * 2

    @staticmethod
    def _lower_edge(tier_index):
        """Smallest age belonging to tier `tier_index`."""
        return timedelta(0) if tier_index == 0 else CACHE_TIERS[tier_index - 1][0]

    @classmethod
    def _directives_of(cls, value):
        """Cache-Control string as a dict."""
        directives = {}
        for part in value.split(","):
            key, _, val = part.strip().partition("=")
            directives[key.lower()] = val or True
        return directives

    @staticmethod
    def _backdate_note(note, age):
        """Age a note's `updated_at`, as `_backdate` does for documents."""
        Note.objects.filter(pk=note.pk).update(updated_at=timezone.now() - age)
        note.refresh_from_db()
        return note

    @staticmethod
    def _directives(response):
        """Cache-Control as a dict, so assertions don't depend on ordering."""
        directives = {}
        for part in response["Cache-Control"].split(","):
            key, _, value = part.strip().partition("=")
            directives[key.lower()] = value or True
        return directives

    @pytest.mark.parametrize("tier_index", range(len(CACHE_TIERS) + 1))
    def test_retrieve_cache_control_matches_tier(self, client, document, tier_index):
        """The response carries exactly the tier its age maps to, checked once
        per configured band.

        Compared against `tiered_cache_control` rather than fixed seconds: the
        table is policy and expected to be retuned, while the view's job - ask
        for the tier and emit it verbatim - does not change when it is. The
        tier values themselves are pinned in `TestTieredCacheControl`.
        """
        self._backdate(document, self._lower_edge(tier_index))
        response = client.get(f"/api/documents/{document.pk}/")
        assert response["Cache-Control"] == tiered_cache_control(document.updated_at)

    def test_retrieve_cache_control_tiers_increase_with_age(self, client, document):
        """The point of the whole exercise: older documents get longer edge
        TTLs. Walks one age from each configured band, so it keeps working
        across a retune and fails if one ever inverts another."""
        s_maxages = []
        for tier_index in range(len(CACHE_TIERS) + 1):
            self._backdate(document, self._lower_edge(tier_index))
            response = client.get(f"/api/documents/{document.pk}/")
            s_maxages.append(int(self._directives(response)["s-maxage"]))
        assert s_maxages == sorted(s_maxages)

    def test_retrieve_cache_control_auth_still_private(self, client, document):
        """Tiering must not leak into the authenticated branch: an
        authenticated read is per-user and must never be publicly cached.
        This is the branch `anonymous_cache_control` used to own."""
        self._backdate(document, self._ancient())
        client.force_authenticate(user=document.user)
        response = client.get(f"/api/documents/{document.pk}/")
        directives = self._directives(response)
        assert directives["private"] is True
        assert "no-cache" in directives
        assert "public" not in directives
        assert "max-age" not in directives
        assert "s-maxage" not in directives

    @pytest.mark.parametrize(
        "hidden",
        [
            {"access": Access.private},
            {"access": Access.public, "status": Status.pending},
            "missing",
        ],
        ids=["private", "processing", "missing"],
    )
    def test_retrieve_anonymous_not_found_is_cacheable(self, client, hidden):
        """The CDN may hold an anonymous 404, tagged so a purge clears it."""
        if hidden == "missing":
            pk = DocumentFactory().pk + 1
        else:
            pk = DocumentFactory(**hidden).pk
        response = client.get(f"/api/documents/{pk}/")
        assert response.status_code == status.HTTP_404_NOT_FOUND
        directives = self._directives(response)
        assert directives["public"] is True
        assert directives["max-age"] == "0"
        assert directives["s-maxage"] == str(settings.CACHE_CONTROL_NOT_FOUND_MAX_AGE)
        assert response["Cache-Tag"] == f"doc-{pk}"

    @pytest.mark.parametrize(
        "token", [None, {"permissions": []}], ids=["session", "token"]
    )
    def test_retrieve_authenticated_not_found_stays_private(self, client, token):
        """A cached 404 must never reach a user who could see the document."""
        document = DocumentFactory(access=Access.private)
        client.force_authenticate(user=UserFactory(), token=token)
        response = client.get(f"/api/documents/{document.pk}/")
        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert "public" not in self._directives(response)
        assert "Cache-Tag" not in response

    @override_settings(CACHE_CONTROL_NOT_FOUND_MAX_AGE=42)
    def test_retrieve_anonymous_not_found_uses_setting(self, client):
        """The 404 TTL is tunable without a deploy."""
        document = DocumentFactory(access=Access.private)
        response = client.get(f"/api/documents/{document.pk}/")
        assert self._directives(response)["s-maxage"] == "42"

    def test_retrieve_not_modified_cache_control(self, client, document):
        """The 304 branch carries the tier too. Without it a conditional hit
        would fall back to whatever default the dispatch decorator applies,
        and the edge would re-validate far more often than the tier intends."""
        self._backdate(document, self._ancient())
        response = client.get(
            f"/api/documents/{document.pk}/",
            HTTP_IF_MODIFIED_SINCE=http_date(document.updated_at.timestamp()),
        )
        assert response.status_code == status.HTTP_304_NOT_MODIFIED
        assert response["Cache-Control"] == tiered_cache_control(document.updated_at)

    def test_retrieve_unhandled_expand_flat_ttl(self, client, document):
        """`~all` sends no Last-Modified, and the edge fabricates one when the
        origin omits it - so a long tier there means the edge answers with a
        bogus 304 for the whole TTL. Those requests stay flat and short."""
        self._backdate(document, self._ancient())
        response = client.get(f"/api/documents/{document.pk}/", {"expand": "~all"})
        assert "Last-Modified" not in response
        directives = self._directives(response)
        assert directives["public"] is True
        assert directives["max-age"] == str(settings.CACHE_CONTROL_MAX_AGE)
        assert "s-maxage" not in directives
        assert "stale-while-revalidate" not in directives

    def test_retrieve_nested_expand_flat_ttl(self, client, document):
        """Same reasoning as ~all for a nested expansion."""
        self._backdate(document, self._ancient())
        NoteFactory.create(document=document, access=Access.public)
        response = client.get(
            f"/api/documents/{document.pk}/", {"expand": "notes.user"}
        )
        assert "Last-Modified" not in response
        directives = self._directives(response)
        assert directives["max-age"] == str(settings.CACHE_CONTROL_MAX_AGE)
        assert "s-maxage" not in directives

    def test_retrieve_handled_expand_is_tiered(self, client, document):
        """A handled expand carries a real Last-Modified, so it is safe to
        tier - `Cache-Tag` reaches every `?expand=` variant on purge.

        The expanded user has to be aged too: the tier follows the newest of
        the document and everything expanded alongside it, so a fresh user
        would hold the whole response in the shortest tier. That is the
        behavior `test_retrieve_handled_expand_tier_follows_newest_relation`
        pins from the other direction.
        """
        self._backdate(document, self._ancient())
        User.objects.filter(pk=document.user_id).update(
            updated_at=timezone.now() - self._ancient()
        )
        response = client.get(f"/api/documents/{document.pk}/", {"expand": "user"})
        assert "Last-Modified" in response
        assert response["Cache-Control"] == tiered_cache_control(document.updated_at)
        # and specifically not the flat fallback the unhandled expands get
        assert "s-maxage" in response["Cache-Control"]

    def test_retrieve_handled_expand_tier_follows_newest_relation(
        self, client, document
    ):
        """The tier keys off the same timestamp as Last-Modified, not the
        document alone. An ancient document with a fresh note, expanded, is
        not safe to cache for a year."""
        self._backdate(document, self._ancient())
        note = NoteFactory.create(document=document, access=Access.public)
        response = client.get(f"/api/documents/{document.pk}/", {"expand": "notes"})
        assert response["Cache-Control"] == tiered_cache_control(note.updated_at)
        assert response["Cache-Control"] != tiered_cache_control(document.updated_at)

    def test_retrieve_tiered_response_still_tagged(self, client, document):
        """Regression: tiering must not displace the Cache-Tag that makes a
        long s-maxage purgeable in the first place."""
        self._backdate(document, self._ancient())
        response = client.get(f"/api/documents/{document.pk}/")
        assert response["Cache-Tag"] == f"doc-{document.pk}"

    def test_editing_a_document_resets_it_to_the_shortest_tier(self, client, document):
        """An edit has to drop the document back to the shortest tier.

        This is the safety property the long tiers depend on. A document
        sitting in the oldest tier is telling every CDN it may hold the
        response for a year; the moment someone edits it, the next response
        has to say something much more cautious, or a subsequent edit would
        be invisible for that year. `AutoLastModifiedField` bumps
        `updated_at` on save, which is what makes this work - so this test
        fails the moment an edit path starts bypassing `save()`.
        """
        self._backdate(document, self._ancient())
        before = client.get(f"/api/documents/{document.pk}/")["Cache-Control"]

        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/", {"title": "Edited"}, format="json"
        )
        assert response.status_code == status.HTTP_200_OK

        client.force_authenticate(user=None)
        after = client.get(f"/api/documents/{document.pk}/")["Cache-Control"]

        document.refresh_from_db()
        assert after == tiered_cache_control(document.updated_at)
        # specifically the shortest tier, not merely a shorter one
        shortest = CACHE_TIERS[0]
        assert self._directives_of(after)["max-age"] == str(shortest[1])
        assert self._directives_of(after)["s-maxage"] == str(shortest[2])
        assert after != before
        assert int(self._directives_of(after)["s-maxage"]) < int(
            self._directives_of(before)["s-maxage"]
        )

    def test_editing_a_note_resets_the_expanded_tier(self, client, document):
        """Editing a note does not touch the document's own `updated_at`, but
        a response that *includes* that note has to re-tier all the same -
        otherwise `?expand=notes` would serve the edited note from a
        year-long edge copy."""
        self._backdate(document, self._ancient())
        note = NoteFactory.create(document=document, access=Access.public)
        self._backdate_note(note, self._ancient())
        before = client.get(f"/api/documents/{document.pk}/", {"expand": "notes"})[
            "Cache-Control"
        ]

        note.title = "Edited note"
        note.save()

        after = client.get(f"/api/documents/{document.pk}/", {"expand": "notes"})[
            "Cache-Control"
        ]
        assert after != before
        assert int(self._directives_of(after)["s-maxage"]) < int(
            self._directives_of(before)["s-maxage"]
        )

    def test_access_flip_does_not_reset_the_tier_on_its_own(self, client, document):
        """A known gap, pinned so it cannot regress silently.

        `update_access` applies the final public flip with a queryset
        `.update()`, which bypasses `save()` and therefore does not fire
        `AutoLastModifiedField`. The tier does not move. It is not a live bug
        today because `_update_access` calls `document.save()` moments
        earlier - so a real access change through the API does re-tier, which
        `test_editing_a_document_resets_it_to_the_shortest_tier` covers - but
        anything that reaches this queryset update without that save would
        leave a stale tier behind.
        """
        self._backdate(document, self._ancient())
        before = client.get(f"/api/documents/{document.pk}/")["Cache-Control"]

        Document.objects.filter(pk=document.pk).update(access=Access.public)

        after = client.get(f"/api/documents/{document.pk}/")["Cache-Control"]
        assert after == before

    def test_conditional_expands_cover_expandable_fields(self):
        """CONDITIONAL_EXPANDS must stay in sync with the serializer's
        expandable_fields - a newly-added expandable relation should force a
        deliberate choice here rather than silently emitting a stale 304"""
        # DocumentCloud
        from documentcloud.documents.views import DocumentViewSet

        assert (
            set(DocumentSerializer.Meta.expandable_fields)
            == DocumentViewSet.CONDITIONAL_EXPANDS
        )

    def test_retrieve_no_file(self, client):
        """Test retrieving a document with a presigned url"""
        document = DocumentFactory(status=Status.nofile)
        client.force_authenticate(user=document.user)
        response = client.get(f"/api/documents/{document.pk}/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert "presigned_url" in response_json

    def test_retrieve_no_file_shared(self, client):
        """Test retrieving a shared document without a file"""
        document = DocumentFactory(status=Status.nofile, access=Access.organization)
        user = UserFactory(organizations=[document.organization])
        client.force_authenticate(user=user)
        response = client.get(f"/api/documents/{document.pk}/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert "presigned_url" not in response_json

    def test_retrieve_expand(self, client, document):
        """Test retrieving a document with an expanded fields"""
        public_note = NoteFactory.create(document=document, access=Access.public)
        private_note = NoteFactory.create(document=document, access=Access.private)
        response = client.get(
            f"/api/documents/{document.pk}/", {"expand": "user,organization,notes"}
        )
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        user_serializer = UserSerializer(document.user)
        organization_serializer = OrganizationSerializer(document.organization)
        public_note_serializer = NoteSerializer(public_note)
        private_note_serializer = NoteSerializer(private_note)
        assert response_json["user"] == user_serializer.data
        assert response_json["organization"] == organization_serializer.data
        assert public_note_serializer.data in response_json["notes"]
        assert private_note_serializer.data not in response_json["notes"]

    def test_retrieve_expand_note_collab(self, client, user):
        """Test retrieving a document with notes"""
        document = DocumentFactory(access=Access.private)
        NoteFactory.create(document=document, access=Access.organization)
        ProjectFactory(edit_documents=[document], edit_collaborators=[user])
        client.force_authenticate(user=user)
        response = client.get(f"/api/documents/{document.pk}/", {"expand": "notes"})
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert len(response_json["notes"]) == 1

    def test_retrieve_expand_note_no_collab(self, client, user):
        """Test retrieving a document with notes"""
        document = DocumentFactory(access=Access.private)
        NoteFactory.create(document=document, access=Access.organization)
        ProjectFactory(edit_documents=[document], collaborators=[user])
        client.force_authenticate(user=user)
        response = client.get(f"/api/documents/{document.pk}/", {"expand": "notes"})
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert len(response_json["notes"]) == 0

    def test_retrieve_bad(self, client):
        """Test retrieving a document you do not have access to"""
        document = DocumentFactory(access=Access.private)
        response = client.get(f"/api/documents/{document.pk}/")
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_update(self, client, document):
        """Test updating a document"""
        client.force_authenticate(user=document.user)
        title = "New Title"
        response = client.patch(
            f"/api/documents/{document.pk}/", {"title": title, "access": "organization"}
        )
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert document.title == title
        assert document.access == Access.organization

    def test_update_public(self, client, document):
        """Test updating a document to public when you are a verified journalist"""
        client.force_authenticate(user=document.user)
        response = client.patch(f"/api/documents/{document.pk}/", {"access": "public"})
        assert response.status_code == status.HTTP_200_OK

    def test_update_bad_public(self, client):
        """Test updating a document to public when you are not a verified journalist"""
        document = DocumentFactory(
            user__membership__organization__verified_journalist=False
        )
        client.force_authenticate(user=document.user)
        response = client.patch(f"/api/documents/{document.pk}/", {"access": "public"})
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_update_bad_file_url(self, client, document):
        """You may not update the file url"""
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/",
            {"file_url": "https://www.example.com/2.pdf"},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_update_bad_ocr_engine(self, client, document):
        """You may not update the ocr_engine"""
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/",
            {"ocr_engine": "textract"},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_update_bad_access(self, client, document):
        """You may not make a document invisible"""
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/", {"access": "invisible"}
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_update_bad_access_processing(self, client):
        """You may not update the access of a processing document"""
        document = DocumentFactory(status=Status.readable, access=Access.public)
        client.force_authenticate(user=document.user)
        response = client.patch(f"/api/documents/{document.pk}/", {"access": "private"})
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_update_bad_processing_token(self, client, document):
        """Only the processing functions with a token may modify certain fields"""
        client.force_authenticate(user=document.user)
        response = client.patch(f"/api/documents/{document.pk}/", {"page_count": 42})
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert document.page_count != 42

    def test_update_processing_token(self, client, document):
        """Only the processing functions with a token may modify certain fields"""
        response = client.patch(
            f"/api/documents/{document.pk}/",
            {"page_count": 42},
            HTTP_AUTHORIZATION=f"processing-token {settings.PROCESSING_TOKEN}",
        )
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert document.page_count == 42

    def test_update_bad_project(self, client, document):
        """Update a documents project using the project membership API only"""
        project = ProjectFactory(user=document.user)
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/", {"projects": [project.pk]}, format="json"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_update_bad_id(self, client, document):
        """You may not update the id"""
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/", {"id": document.pk + 1}
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["id"] == document.pk
        assert Document.objects.count() == 1

    def test_update_data(self, client, document):
        """Test updating a document's data directly"""
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/",
            {"data": {"color": ["blue"]}},
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert document.data["color"] == ["blue"]

    def test_update_data_long(self, client, document):
        """Test updating a document's data directly with a value that is too long"""
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/",
            {"data": {"color": ["a" * 301]}},
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_update_owner(self, client, document, user, organization):
        """Test updating a document's owner"""
        organization.users.add(document.user, user)
        client.force_authenticate(user=document.user)
        response = client.patch(f"/api/documents/{document.pk}/", {"user": user.pk})
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert document.user == user

    def test_update_owner_bad_new(self, client, document, user):
        """Test updating a document's owner"""
        client.force_authenticate(user=document.user)
        response = client.patch(f"/api/documents/{document.pk}/", {"user": user.pk})
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        document.refresh_from_db()
        assert document.user != user

    def test_update_owner_bad_old(self, client, document, user):
        """Test updating a document's owner"""
        client.force_authenticate(user=user)
        response = client.patch(f"/api/documents/{document.pk}/", {"user": user.pk})
        assert response.status_code == status.HTTP_403_FORBIDDEN
        document.refresh_from_db()
        assert document.user != user

    def test_update_owner_bad_steal(self, client, document, user, organization):
        """Test updating a document's owner"""
        document.access = Access.organization
        document.organization = organization
        document.save()
        organization.users.add(document.user, user)
        client.force_authenticate(user=user)
        response = client.patch(f"/api/documents/{document.pk}/", {"user": user.pk})
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert document.user != user

    def test_update_text(self, client, mocker):
        """Test updating a documents text"""
        mock_set_page_text = mocker.patch("documentcloud.documents.views.set_page_text")
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)
        pages = [
            {"page_number": 0, "text": "Page 1 text"},
            {"page_number": 1, "text": "Page 2 text"},
        ]
        response = client.patch(
            f"/api/documents/{document.pk}/",
            {"pages": pages},
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        mock_set_page_text.delay.assert_called_once_with(document.pk, pages)

    def test_update_text_bad_page(self, client):
        """Test updating a documents text with a bad page number"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/",
            {
                "pages": [
                    {"page_number": 0, "text": "Page 1 text"},
                    {"page_number": 3, "text": "Page 2 text"},
                ]
            },
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_update_text_positions(self, client):
        """Test updating a documents text and positions"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/",
            {
                "pages": [
                    {
                        "page_number": 0,
                        "text": "Page 1 text",
                        "positions": [
                            {
                                "text": "Page",
                                "x1": 0.1,
                                "x2": 0.2,
                                "y1": 0.1,
                                "y2": 0.2,
                                "metadata": {"type": "word"},
                            },
                            {
                                "text": "1",
                                "x1": 0.3,
                                "x2": 0.4,
                                "y1": 0.1,
                                "y2": 0.2,
                                "metadata": {"type": "word"},
                            },
                            {
                                "text": "text",
                                "x1": 0.5,
                                "x2": 0.6,
                                "y1": 0.1,
                                "y2": 0.2,
                                "metadata": {"type": "word"},
                            },
                        ],
                    },
                ]
            },
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK

    def test_bulk_update(self, client, user):
        """Test updating multiple documents"""
        client.force_authenticate(user=user)
        documents = DocumentFactory.create_batch(7, user=user, access=Access.private)
        response = client.patch(
            "/api/documents/",
            [{"id": d.pk, "source": "Daily Planet"} for d in documents[:4]],
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        response_json = json.loads(response.content)
        assert len(response_json) == 4

        assert Document.objects.filter(source="Daily Planet").count() == 4

    def test_bulk_update_bad(self, client, user):
        """Test updating multiple documents, without permissions for all"""
        client.force_authenticate(user=user)
        good_document = DocumentFactory(user=user, access=Access.public)
        bad_document = DocumentFactory(access=Access.public)
        response = client.patch(
            "/api/documents/",
            [
                {"id": good_document.pk, "access": "private"},
                {"id": bad_document.pk, "access": "private"},
            ],
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        good_document.refresh_from_db()
        assert good_document.access == Access.public
        bad_document.refresh_from_db()
        assert bad_document.access == Access.public

    def test_bulk_update_missing(self, client, user):
        """Test updating multiple documents, with some missing"""
        client.force_authenticate(user=user)
        document = DocumentFactory(user=user, access=Access.private)
        response = client.patch(
            "/api/documents/",
            [{"id": document.pk, "access": "public"}, {"id": 1234, "access": "public"}],
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        document.refresh_from_db()
        assert document.access == Access.private
        assert not Document.objects.filter(pk=1234).exists()

    def test_bulk_update_excess(self, client, user):
        """Attempt to update too many documents"""
        client.force_authenticate(user=user)
        num = settings.REST_BULK_LIMIT + 1
        documents = DocumentFactory.create_batch(num, user=user, access=Access.private)
        response = client.patch(
            "/api/documents/",
            [{"id": document.pk, "access": "public"} for document in documents],
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_bulk_update_access(self, client, user):
        """Test updating multiple documents access"""
        client.force_authenticate(user=user)
        documents = DocumentFactory.create_batch(3, user=user, access=Access.public)
        # make sure a processing document doesn't block other documents
        DocumentFactory(user=user, status=Status.readable)
        response = client.patch(
            "/api/documents/",
            [{"id": d.pk, "access": "private"} for d in documents],
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        for document in documents:
            document.refresh_from_db()
            assert document.access == Access.private

    def test_bulk_update_access_bad(self, client, user):
        """Test updating multiple documents access"""
        client.force_authenticate(user=user)
        documents = DocumentFactory.create_batch(
            3, user=user, access=Access.private, status=Status.pending
        )
        response = client.patch(
            "/api/documents/",
            [{"id": d.pk, "access": "public"} for d in documents],
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_bulk_update_bad_id(self, client, user):
        """Test updating multiple documents, with bad ID"""
        client.force_authenticate(user=user)
        response = client.patch(
            "/api/documents/", [{"id": "a", "access": "private"}], format="json"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_bulk_update_missing_id(self, client, user):
        """Test updating multiple documents, with missing IDs"""
        client.force_authenticate(user=user)
        response = client.patch(
            "/api/documents/", [{"access": "private"}], format="json"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_bulk_update_owner(self, client, user, organization):
        """Test updating a document's owner"""
        my_document = DocumentFactory(
            user=user, organization=organization, access=Access.organization
        )
        other_document = DocumentFactory(
            organization=organization, access=Access.organization
        )
        organization.users.add(other_document.user, user)
        client.force_authenticate(user=user)
        response = client.patch(
            "/api/documents/",
            [{"id": my_document.pk, "user": other_document.user.pk}],
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        my_document.refresh_from_db()
        assert my_document.user == other_document.user

    def test_bulk_update_perm_queries(self, client, user, django_assert_num_queries):
        """Test bulk update queries for permission checking"""
        documents = DocumentFactory.create_batch(10, user=user, access=Access.public)
        client.force_authenticate(user=user)
        with django_assert_num_queries(15):
            response = client.patch(
                "/api/documents/",
                [{"id": d.pk, "source": "My source"} for d in documents],
                format="json",
            )
        assert response.status_code == status.HTTP_200_OK

    def test_destroy(self, client, document):
        """Test destroying a document"""
        client.force_authenticate(user=document.user)
        response = client.delete(f"/api/documents/{document.pk}/")
        assert response.status_code == status.HTTP_204_NO_CONTENT
        document.refresh_from_db()
        assert document.status == Status.deleted

    def test_bulk_destroy(self, client, user):
        """Test deleting multiple documents"""
        client.force_authenticate(user=user)
        documents = DocumentFactory.create_batch(4, user=user)
        doc_ids = ",".join(str(d.pk) for d in documents[:2])
        response = client.delete(f"/api/documents/?id__in={doc_ids}")
        assert response.status_code == status.HTTP_204_NO_CONTENT
        # make sure only first 2 were deleted
        for document in documents[:2]:
            document.refresh_from_db()
            assert document.status == Status.deleted
        for document in documents[2:]:
            document.refresh_from_db()
            assert document.status != Status.deleted

    def test_bulk_destroy_no_filter(self, client, user):
        """May not delete *all* the documents"""
        client.force_authenticate(user=user)
        documents = DocumentFactory.create_batch(2, user=user)
        response = client.delete("/api/documents/")
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        for document in documents:
            document.refresh_from_db()
            assert document.status != Status.deleted

    def test_bulk_destroy_bad(self, client, user):
        """Test deleting multiple documents without permission"""
        client.force_authenticate(user=user)
        good_document = DocumentFactory(user=user, access=Access.public)
        bad_document = DocumentFactory(access=Access.public)
        response = client.delete(
            f"/api/documents/?id__in={good_document.pk},{bad_document.pk}"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        good_document.refresh_from_db()
        assert good_document.status != Status.deleted
        bad_document.refresh_from_db()
        assert bad_document.status != Status.deleted

    def test_bulk_destroy_excess(self, client, user):
        """Attempt to delete too many documents"""
        client.force_authenticate(user=user)
        num = settings.REST_BULK_LIMIT + 1
        documents = DocumentFactory.create_batch(num, user=user)
        doc_ids = ",".join(str(d.pk) for d in documents)
        response = client.delete(f"/api/documents/?id__in={doc_ids}")
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_update_invalidates_cache(self, client, document, mocker):
        """A plain edit purges the document's CDN caches."""
        mock_invalidate = mocker.patch(
            "documentcloud.documents.views.invalidate_cache.delay"
        )
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/", {"title": "New Title"}
        )
        run_commit_hooks()
        assert response.status_code == status.HTTP_200_OK
        mock_invalidate.assert_called_once_with(document.pk)

    def test_update_access_private_invalidates_cache(self, client, mocker):
        """A public -> private flip must purge - otherwise the public copy
        keeps being served from the CDN (the privacy case)."""
        document = DocumentFactory(access=Access.public)
        mock_invalidate = mocker.patch(
            "documentcloud.documents.views.invalidate_cache.delay"
        )
        client.force_authenticate(user=document.user)
        response = client.patch(f"/api/documents/{document.pk}/", {"access": "private"})
        run_commit_hooks()
        assert response.status_code == status.HTTP_200_OK
        mock_invalidate.assert_called_once_with(document.pk)

    def test_bulk_update_invalidates_cache_in_one_batch(self, client, user, mocker):
        """A bulk edit purges every touched document in a single task."""
        mock_invalidate = mocker.patch(
            "documentcloud.documents.views.invalidate_cache.delay"
        )
        documents = DocumentFactory.create_batch(3, user=user, access=Access.public)
        client.force_authenticate(user=user)
        response = client.patch(
            "/api/documents/",
            [{"id": d.pk, "source": "Daily Planet"} for d in documents],
            format="json",
        )
        run_commit_hooks()
        assert response.status_code == status.HTTP_200_OK
        mock_invalidate.assert_called_once()
        # variadic: pks are spread as positional args
        assert set(mock_invalidate.call_args[0]) == {d.pk for d in documents}

    def test_destroy_invalidates_cache(self, client, document, mocker):
        """Deleting a document purges its CDN caches."""
        mock_invalidate = mocker.patch(
            "documentcloud.documents.tasks.invalidate_cache.delay"
        )
        client.force_authenticate(user=document.user)
        response = client.delete(f"/api/documents/{document.pk}/")
        run_commit_hooks()
        assert response.status_code == status.HTTP_204_NO_CONTENT
        mock_invalidate.assert_called_once_with(document.pk)

    def test_modification_marks_cache_dirty(self, client, mocker):
        """Page modifications rewrite the PDF/images at the same URLs, so the
        cache must be invalidated once processing finishes - flagged the same
        way redaction does."""
        document = DocumentFactory(page_count=2)
        mocker.patch("documentcloud.documents.views.modify.delay")
        client.force_authenticate(user=document.user)
        response = client.post(
            f"/api/documents/{document.pk}/modifications/",
            [{"page": "0"}],
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED
        document.refresh_from_db()
        assert document.cache_dirty is True

    def test_modification_queued_after_commit(self, client, mocker):
        """The modify job must not start before `pending` is committed - its first
        processing PATCH would otherwise read the stale status and save it back
        over `pending`"""
        document = DocumentFactory(page_count=2)
        mock_modify = mocker.patch("documentcloud.documents.views.modify.delay")
        client.force_authenticate(user=document.user)
        response = client.post(
            f"/api/documents/{document.pk}/modifications/",
            [{"page": "0"}],
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED
        mock_modify.assert_not_called()
        run_commit_hooks()
        mock_modify.assert_called_once()

    def _finish_processing(self, client, document):
        """Send the processing callback that marks a document as done"""
        client.force_authenticate(user=None)
        return client.patch(
            f"/api/documents/{document.pk}/",
            {"status": "success"},
            HTTP_AUTHORIZATION=f"processing-token {settings.PROCESSING_TOKEN}",
        )

    def test_finish_processing_public_upload_purges(self, client, mocker):
        """A public upload purges on completion without `cache_dirty`."""
        mock_invalidate = mocker.patch(
            "documentcloud.documents.tasks.invalidate_cache.delay"
        )
        document = DocumentFactory(access=Access.public, status=Status.pending)
        assert document.cache_dirty is False

        response = self._finish_processing(client, document)
        run_commit_hooks()

        assert response.status_code == status.HTTP_200_OK
        mock_invalidate.assert_called_once_with(document.pk)

    def test_finish_reprocessing_public_purges(self, client, mocker):
        """Reprocessing hides a public document until it finishes."""
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        mock_invalidate = mocker.patch(
            "documentcloud.documents.tasks.invalidate_cache.delay"
        )
        document = DocumentFactory(access=Access.public)
        client.force_authenticate(user=document.user)
        response = client.post(f"/api/documents/{document.pk}/process/")
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert document.status == Status.pending
        assert document.cache_dirty is False

        response = self._finish_processing(client, document)
        run_commit_hooks()

        assert response.status_code == status.HTTP_200_OK
        mock_invalidate.assert_called_once_with(document.pk)

    def test_process(self, client, document, mocker):
        """Test processing a document"""
        # pretend the file exists
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        client.force_authenticate(user=document.user)
        response = client.post(f"/api/documents/{document.pk}/process/")
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert document.status == Status.pending

    def test_process_force_ocr(self, client, document, mocker):
        """Test processing a document and force ocr"""
        # pretend the file exists
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        client.force_authenticate(user=document.user)
        response = client.post(
            f"/api/documents/{document.pk}/process/", {"force_ocr": True}
        )
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert document.status == Status.pending

    def test_process_ocr_engine_free(self, client, document, mocker):
        """Must have a paid account to use Textract"""
        # pretend the file exists
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        client.force_authenticate(user=document.user)
        response = client.post(
            f"/api/documents/{document.pk}/process/", {"ocr_engine": "textract"}
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_process_ocr_engine(self, client, mocker):
        """Test setting ocr_engine"""
        org = ProfessionalOrganizationFactory()
        user = UserFactory(organizations=[org])
        document = DocumentFactory(user=user)
        # pretend the file exists
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        client.force_authenticate(user=user)
        response = client.post(
            f"/api/documents/{document.pk}/process/", {"ocr_engine": "textract"}
        )
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert document.status == Status.pending

    def test_process_ocr_engine_bad_lang(self, client, mocker):
        """Textract does not support all languages"""
        org = ProfessionalOrganizationFactory()
        user = UserFactory(organizations=[org])
        document = DocumentFactory(user=user, language="ara")
        # pretend the file exists
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        client.force_authenticate(user=user)
        response = client.post(
            f"/api/documents/{document.pk}/process/",
            {"ocr_engine": "textract"},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_process_bad(self, client, user, document, mocker):
        """Test processing a document you do not have edit permissions to"""
        # pretend the file exists
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        client.force_authenticate(user=user)
        response = client.post(f"/api/documents/{document.pk}/process/")
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_process_bad_status(self, client, mocker):
        """Test processing a document thats already processing"""
        document = DocumentFactory(status=Status.pending)
        # pretend the file exists
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        client.force_authenticate(user=document.user)
        response = client.post(f"/api/documents/{document.pk}/process/")
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_bulk_process(self, client, user, mocker, django_assert_num_queries):
        """Test processing multiple documents"""
        # pretend the files exists
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        documents = DocumentFactory.create_batch(2, user=user)
        client.force_authenticate(user=user)
        with django_assert_num_queries(10):
            response = client.post(
                "/api/documents/process/",
                [{"id": d.pk} for d in documents],
                format="json",
            )
        assert response.status_code == status.HTTP_200_OK
        for document in documents:
            document.refresh_from_db()
            assert document.status == Status.pending

    def test_bulk_process_ocr_engine(self, client, mocker):
        """Test processing multiple documents with textract"""
        org = ProfessionalOrganizationFactory()
        user = UserFactory(organizations=[org])
        # pretend the files exists
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        documents = DocumentFactory.create_batch(2, user=user)
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/process/",
            [{"id": d.pk, "ocr_engine": "textract"} for d in documents],
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        for document in documents:
            document.refresh_from_db()
            assert document.status == Status.pending

    def test_bulk_process_old_format(self, client, user, mocker):
        """Test processing multiple documents using old data format"""
        # pretend the files exists
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        documents = DocumentFactory.create_batch(2, user=user)
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/process/", {"ids": [d.pk for d in documents]}, format="json"
        )
        assert response.status_code == status.HTTP_200_OK
        for document in documents:
            document.refresh_from_db()
            assert document.status == Status.pending

    def test_bulk_process_force_ocr(self, client, user, mocker):
        """Test processing multiple documents, force some OCR"""
        # pretend the files exists
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        documents = DocumentFactory.create_batch(2, user=user)
        force_ocrs = [False, True]
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/process/",
            [{"id": d.pk, "force_ocr": f} for (d, f) in zip(documents, force_ocrs)],
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        for document in documents:
            document.refresh_from_db()
            assert document.status == Status.pending

    def test_bulk_process_no_data(self, client, user, mocker):
        """Test processing multiple documents without specifying the documents"""
        mocker.patch("documentcloud.documents.views.process")
        # pretend the files exists
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        client.force_authenticate(user=user)
        response = client.post("/api/documents/process/")
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_bulk_process_no_id(self, client, user):
        """Test processing multiple documents with missing IDs"""
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/process/", [{"force_ocr": True}], format="json"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_bulk_process_bad(self, client, user, mocker):
        """Test processing multiple documents without permission"""
        mocker.patch("documentcloud.documents.views.process")
        # pretend the files exists
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        good_document = DocumentFactory(user=user, access=Access.public)
        bad_document = DocumentFactory(access=Access.public)
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/process/",
            [{"id": good_document.pk}, {"id": bad_document.pk}],
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_bulk_process_bad_ids(self, client, user):
        """Test processing multiple non existent documents"""
        documents = DocumentFactory.create_batch(2, user=user)
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/process/",
            [{"id": d.pk} for d in documents] + [{"id": 9999}],
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_bulk_process_excess(self, client, user, mocker):
        """Test processing too many multiple documents"""
        # pretend the file exists
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=True
        )
        num = settings.REST_BULK_LIMIT + 1
        documents = DocumentFactory.create_batch(num, user=user)
        client.force_authenticate(user=user)
        response = client.post(
            "/api/documents/process/", [{"id": d.pk} for d in documents], format="json"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_update_noindex(self, client, document):
        """Test updating a document to be unindexed"""
        client.force_authenticate(user=document.user)
        response = client.patch(f"/api/documents/{document.pk}/", {"noindex": True})
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert document.noindex

    def test_update_unnoindex(self, client, document):
        """Test updating a document to be unindexed"""
        client.force_authenticate(user=document.user)
        response = client.patch(f"/api/documents/{document.pk}/", {"noindex": False})
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert not document.noindex

    def test_revision_control(self, client, document, mocker):
        """Test revision control"""
        mock_copy = mocker.patch("documentcloud.common.environment.storage.copy")
        mocker.patch(
            "documentcloud.common.environment.storage.exists", return_value=False
        )

        # revision control cannot be turned on by non-paid users
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/", {"revision_control": True}
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

        # turn revision control on
        ProfessionalOrganizationFactory(members=[document.user])
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/", {"revision_control": True}
        )
        assert response.status_code == status.HTTP_200_OK
        # turning revision control on creates an initial revision
        assert document.revisions.count() == 1
        assert document.revisions.last().comment == "Enable"
        mock_copy.assert_called_with(
            document.doc_path,
            path.doc_revision_path(document.pk, document.slug, 1, "pdf"),
        )

        # create another revision
        document.refresh_from_db()
        document.create_revision(document.user.pk, "Testing")
        document.status = Status.pending
        document.save()
        assert document.revisions.count() == 2
        assert document.revisions.last().comment == "Testing"

        # creating the revision does not copy yet
        mock_copy.assert_called_with(
            document.doc_path,
            path.doc_revision_path(document.pk, document.slug, 1, "pdf"),
        )
        # patching the document to success copies the document
        client.force_authenticate(user=None)
        response = client.patch(
            f"/api/documents/{document.pk}/",
            {"status": "success"},
            HTTP_AUTHORIZATION=f"processing-token {settings.PROCESSING_TOKEN}",
        )
        mock_copy.assert_called_with(
            document.doc_path,
            path.doc_revision_path(document.pk, document.slug, 2, "pdf"),
        )

        # view the revisions
        client.force_authenticate(user=document.user)
        response = client.get(
            f"/api/documents/{document.pk}/", {"expand": "revisions,sections,notes"}
        )
        assert len(response.json()["revisions"]) == 2
        revision_url = response.json()["revisions"][0]["url"]
        response = client.get(revision_url)
        assert response.status_code == status.HTTP_302_FOUND

        # non-editors may not see revisions
        client.force_authenticate(user=None)
        response = client.get(f"/api/documents/{document.pk}/", {"expand": "revisions"})
        assert "revisions" not in response.json()
        response = client.get(revision_url)
        assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.django_db()
class TestDocumentErrorAPI:
    def test_list(self, client, document):
        """List the errors of a document"""
        size = 10
        DocumentErrorFactory.create_batch(size, document=document)
        response = client.get(f"/api/documents/{document.pk}/errors/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert len(response_json["results"]) == size

    def test_create(self, client, document):
        """Create an error"""
        response = client.post(
            f"/api/documents/{document.pk}/errors/",
            {"message": "An error has occurred"},
            HTTP_AUTHORIZATION=f"processing-token {settings.PROCESSING_TOKEN}",
        )
        assert response.status_code == status.HTTP_201_CREATED
        response_json = response.json()
        assert DocumentError.objects.filter(pk=response_json["id"]).exists()

    def test_create_bad(self, client, document):
        """Only the processing functions my create errors"""
        client.force_authenticate(user=document.user)
        response = client.post(
            f"/api/documents/{document.pk}/errors/",
            {"message": "An error has occurred"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db()
class TestNoteAPI:
    def test_list(self, client, document):
        """List the notes of a document"""
        size = 10
        NoteFactory.create_batch(size, document=document)
        response = client.get(f"/api/documents/{document.pk}/notes/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert len(response_json["results"]) == size

    def test_list_anonymous_not_found_is_cacheable(self, client):
        """The CDN may hold an anonymous 404, tagged with the document's id."""
        document = DocumentFactory(access=Access.private)
        response = client.get(f"/api/documents/{document.pk}/notes/")
        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert "public" in response["Cache-Control"]
        assert "max-age=0" in response["Cache-Control"]
        assert response["Cache-Tag"] == f"doc-{document.pk}"

    @pytest.mark.parametrize(
        "token", [None, {"permissions": []}], ids=["session", "token"]
    )
    def test_list_authenticated_not_found_stays_private(self, client, token):
        """A cached 404 must never reach a user who could see the document."""
        document = DocumentFactory(access=Access.private)
        client.force_authenticate(user=UserFactory(), token=token)
        response = client.get(f"/api/documents/{document.pk}/notes/")
        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert "public" not in response["Cache-Control"]
        assert "Cache-Tag" not in response

    @pytest.mark.parametrize("expand", ["", "~all", "user.organization,organization"])
    @override_settings(DEBUG=True)
    def test_list_queries(self, client, document, expand):
        """Queries should be constant"""
        small_size = 1
        NoteFactory.create_batch(small_size, document=document)
        reset_queries()
        client.get(f"/api/documents/{document.pk}/notes/?expand={expand}")
        num_queries = len(connection.queries)

        size = 10
        NoteFactory.create_batch(size, document=document)
        reset_queries()
        response = client.get(f"/api/documents/{document.pk}/notes/?expand={expand}")
        assert num_queries == len(connection.queries)
        assert len(response.json()["results"]) == size + small_size

    def test_create_public(self, client):
        """Create a public note"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)
        response = client.post(
            f"/api/documents/{document.pk}/notes/",
            {
                "title": "Test",
                "content": "Lorem Ipsum",
                "page_number": 1,
                "x1": 0.1,
                "x2": 0.2,
                "y1": 0.3,
                "y2": 0.4,
                "access": "public",
            },
        )
        assert response.status_code == status.HTTP_201_CREATED
        response_json = response.json()
        assert Note.objects.filter(pk=response_json["id"]).exists()

    def test_create_public_bad(self, client, user):
        """You may only create public notes on documents you can edit"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=user)
        response = client.post(
            f"/api/documents/{document.pk}/notes/",
            {
                "title": "Test",
                "content": "Lorem Ipsum",
                "page_number": 1,
                "x1": 0.1,
                "x2": 0.2,
                "y1": 0.3,
                "y2": 0.4,
                "access": "public",
            },
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_create_page_note(self, client):
        """Create a page level note"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)
        response = client.post(
            f"/api/documents/{document.pk}/notes/",
            {
                "title": "Test",
                "content": "Lorem Ipsum",
                "page_number": 1,
                "access": "public",
            },
        )
        assert response.status_code == status.HTTP_201_CREATED

    def test_create_page_note2(self, client):
        """Create a page level note"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)
        response = client.post(
            f"/api/documents/{document.pk}/notes/",
            {
                "title": "Test",
                "content": "Lorem Ipsum",
                "page_number": 1,
                "access": "public",
                "x1": None,
                "x2": None,
                "y1": None,
                "y2": None,
            },
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED

    def test_create_partial_coords(self, client):
        """You must specify all or none of the coordinates"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)
        response = client.post(
            f"/api/documents/{document.pk}/notes/",
            {
                "title": "Test",
                "content": "Lorem Ipsum",
                "page_number": 1,
                "access": "public",
                "x1": 0.1,
            },
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_create_bad_coords(self, client):
        """Coordinates must be in order"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)
        response = client.post(
            f"/api/documents/{document.pk}/notes/",
            {
                "title": "Test",
                "content": "Lorem Ipsum",
                "page_number": 1,
                "access": "public",
                "x1": 0.1,
                "x2": 0.2,
                "y1": 0.3,
                "y2": 0.2,
            },
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_create_private(self, client, user):
        """Create a private note"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=user)
        response = client.post(
            f"/api/documents/{document.pk}/notes/",
            {
                "title": "Test",
                "content": "Lorem Ipsum",
                "page_number": 1,
                "x1": 0.1,
                "x2": 0.2,
                "y1": 0.3,
                "y2": 0.4,
                "access": "private",
            },
        )
        assert response.status_code == status.HTTP_201_CREATED
        response_json = response.json()
        assert Note.objects.filter(pk=response_json["id"]).exists()

    def test_create_bad_page(self, client):
        """Create a note on a non existing page"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)
        response = client.post(
            f"/api/documents/{document.pk}/notes/",
            {"title": "Test", "page_number": 2, "access": "public"},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

        response = client.post(
            f"/api/documents/{document.pk}/notes/",
            {"title": "Test", "page_number": -1, "access": "public"},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_retrieve(self, client, note):
        """Test retrieving a note"""

        response = client.get(f"/api/documents/{note.document.pk}/notes/{note.pk}/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        serializer = NoteSerializer(note)
        assert response_json == serializer.data

    def test_retrieve_expand(self, client, note):
        """Test retrieving a note with an expanded user and organization"""
        response = client.get(
            f"/api/documents/{note.document.pk}/notes/{note.pk}/",
            {"expand": "user,organization"},
        )
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        user_serializer = UserSerializer(note.user)
        organization_serializer = OrganizationSerializer(note.organization)
        assert response_json["user"] == user_serializer.data
        assert response_json["organization"] == organization_serializer.data

    def test_retrieve_bad(self, client):
        """Test retrieving a note you do not have access to"""

        note = NoteFactory(access=Access.private)
        response = client.get(f"/api/documents/{note.document.pk}/notes/{note.pk}/")
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_retrieve_bad_document(self, client):
        """Test retrieving a note on a document you do not have access to"""

        note = NoteFactory(document__access=Access.private)
        response = client.get(f"/api/documents/{note.document.pk}/notes/{note.pk}/")
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_update(self, client, note):
        """Test updating a note"""
        client.force_authenticate(user=note.user)
        title = "New Title"
        response = client.patch(
            f"/api/documents/{note.document.pk}/notes/{note.pk}/", {"title": title}
        )
        assert response.status_code == status.HTTP_200_OK
        note.refresh_from_db()
        assert note.title == title

    def test_update_access(self, client, note):
        """A note's access may be freely changed on a document you can edit"""
        client.force_authenticate(user=note.user)
        response = client.patch(
            f"/api/documents/{note.document.pk}/notes/{note.pk}/",
            {"access": "organization"},
        )
        assert response.status_code == status.HTTP_200_OK
        note.refresh_from_db()
        assert note.access == Access.organization

    def test_update_access_bad_from_private(self, client, user):
        """A note may not be switched from private to public/organization
        if you do not have edit access on the document
        """
        note = NoteFactory(user=user, access=Access.private)
        client.force_authenticate(user=user)
        response = client.patch(
            f"/api/documents/{note.document.pk}/notes/{note.pk}/", {"access": "public"}
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_destroy(self, client, note):
        """Test destroying a document"""
        client.force_authenticate(user=note.user)
        response = client.delete(f"/api/documents/{note.document.pk}/notes/{note.pk}/")
        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert not Note.objects.filter(pk=note.pk).exists()


@pytest.mark.django_db()
class TestSectionAPI:
    def test_list(self, client, document):
        """List the sections of a document"""
        size = 10
        SectionFactory.create_batch(size, document=document)
        response = client.get(f"/api/documents/{document.pk}/sections/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert len(response_json["results"]) == size

    def test_create(self, client):
        """Create a section"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)
        response = client.post(
            f"/api/documents/{document.pk}/sections/",
            {"title": "Test", "page_number": 1},
        )
        assert response.status_code == status.HTTP_201_CREATED
        response_json = response.json()
        assert Section.objects.filter(pk=response_json["id"]).exists()

    def test_create_bad_permission(self, client, user):
        """You may only create sections on documents you can edit"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=user)
        response = client.post(
            f"/api/documents/{document.pk}/sections/",
            {"title": "Test", "page_number": 1},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_create_bad_page(self, client):
        """You may not create sections on non existent pages"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)

        response = client.post(
            f"/api/documents/{document.pk}/sections/",
            {"title": "Test", "page_number": 9},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        response = client.post(
            f"/api/documents/{document.pk}/sections/",
            {"title": "Test", "page_number": -1},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_create_bad_duplicate(self, client):
        """You may not create more than one section per page"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)

        response = client.post(
            f"/api/documents/{document.pk}/sections/",
            {"title": "Test", "page_number": 0},
        )
        assert response.status_code == status.HTTP_201_CREATED
        response = client.post(
            f"/api/documents/{document.pk}/sections/",
            {"title": "Test", "page_number": 0},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_retrieve(self, client, section):
        """Test retrieving a section"""

        response = client.get(
            f"/api/documents/{section.document.pk}/sections/{section.pk}/"
        )
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        serializer = SectionSerializer(section)
        assert response_json == serializer.data
        # timestamps are exposed in the API output
        assert "created_at" in response_json
        assert "updated_at" in response_json

    def test_retrieve_bad_document(self, client):
        """Test retrieving a section on a document you do not have access to"""

        section = SectionFactory(document__access=Access.private)
        response = client.get(
            f"/api/documents/{section.document.pk}/sections/{section.pk}/"
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_update(self, client, section):
        """Test updating a section"""
        client.force_authenticate(user=section.document.user)
        title = "New Title"
        response = client.patch(
            f"/api/documents/{section.document.pk}/sections/{section.pk}/",
            {"title": title},
        )
        assert response.status_code == status.HTTP_200_OK
        section.refresh_from_db()
        assert section.title == title

    def test_update_put(self, client, section):
        """Test updating a section
        A section should not conflict with its own page number
        """
        client.force_authenticate(user=section.document.user)
        title = "New Title"
        response = client.put(
            f"/api/documents/{section.document.pk}/sections/{section.pk}/",
            {"title": title, "page_number": section.page_number},
        )
        assert response.status_code == status.HTTP_200_OK
        section.refresh_from_db()
        assert section.title == title

    def test_update_bad(self, client, user, section):
        """You may not update a section on a document you do not have edit access to"""
        client.force_authenticate(user=user)
        title = "New Title"
        response = client.patch(
            f"/api/documents/{section.document.pk}/sections/{section.pk}/",
            {"title": title},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_destroy(self, client, section):
        """Test destroying a section"""
        client.force_authenticate(user=section.document.user)
        response = client.delete(
            f"/api/documents/{section.document.pk}/sections/{section.pk}/"
        )
        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert not Section.objects.filter(pk=section.pk).exists()

    def test_destroy_bad(self, client, user, section):
        """You may not destroy a section on a document you do now have edit access to"""
        client.force_authenticate(user=user)
        response = client.delete(
            f"/api/documents/{section.document.pk}/sections/{section.pk}/"
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db()
class TestLegacyEntityAPI:
    def test_list(self, client, document):
        """List the entities of a document"""
        size = 10
        LegacyEntityFactory.create_batch(size, document=document)
        response = client.get(f"/api/documents/{document.pk}/legacy_entities/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert len(response_json["results"]) == size


@pytest.mark.django_db()
class TestEntityDateAPI:
    def test_list(self, client, document):
        """List the entitie dates of a document"""
        size = 10
        EntityDateFactory.create_batch(size, document=document)
        response = client.get(f"/api/documents/{document.pk}/dates/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert len(response_json["results"]) == size


@pytest.mark.django_db()
class TestDataAPI:
    def _compare_json(self, this, other):
        """Compare without regards to ordering"""
        for key, value in this.items():
            assert sorted(value) == sorted(other[key])

    def test_list(self, client):
        """List the data for a document"""
        document = DocumentFactory(data={"color": ["red", "blue"], "state": ["ma"]})
        response = client.get(f"/api/documents/{document.pk}/data/")
        assert response.status_code == status.HTTP_200_OK
        self._compare_json(response.json(), document.data)

    def test_list_bad(self, client):
        """List the data for a document you cannot view"""
        document = DocumentFactory(
            access=Access.private, data={"color": ["red", "blue"], "state": ["ma"]}
        )
        response = client.get(f"/api/documents/{document.pk}/data/")
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_retrieve(self, client):
        """List the values for a key"""
        document = DocumentFactory(data={"color": ["red", "blue"], "state": ["ma"]})
        response = client.get(f"/api/documents/{document.pk}/data/color/")
        assert response.status_code == status.HTTP_200_OK
        assert sorted(response.json()) == sorted(document.data["color"])

    def test_update(self, client, document):
        """Add a new key value pair to a document"""
        client.force_authenticate(user=document.user)
        response = client.put(
            f"/api/documents/{document.pk}/data/color/",
            {"values": ["red"]},
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        self._compare_json(document.data, {"color": ["red"]})

    def test_update_existing(self, client):
        """Overwrite a key value pair to a document"""
        document = DocumentFactory(data={"color": ["red", "blue"], "state": ["ma"]})
        client.force_authenticate(user=document.user)
        response = client.put(
            f"/api/documents/{document.pk}/data/color/",
            {"values": ["green", "yellow"]},
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        self._compare_json(
            document.data, {"color": ["green", "yellow"], "state": ["ma"]}
        )

    def test_update_bad_access(self, client, document, user):
        """Add a new key value pair to a document for a document you cannot edit"""
        client.force_authenticate(user=user)
        response = client.put(
            f"/api/documents/{document.pk}/data/color/",
            {"values": ["red"]},
            format="json",
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_update_bad_key(self, client, document):
        """Try adding a non alphanumeric key"""
        client.force_authenticate(user=document.user)
        response = client.put(
            f"/api/documents/{document.pk}/data/bad:key/",
            {"values": ["red"]},
            format="json",
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_update_duplicate(self, client, document):
        """Add a new key value pair to a document with duplicates"""
        client.force_authenticate(user=document.user)
        response = client.put(
            f"/api/documents/{document.pk}/data/color/",
            {"values": ["red", "blue", "red"]},
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        self._compare_json(document.data, {"color": ["red", "blue"]})

    def test_update_long(self, client, document):
        """Add a new key value pair to a document that is too long"""
        client.force_authenticate(user=document.user)
        response = client.put(
            f"/api/documents/{document.pk}/data/color/",
            {"values": ["a" * 301]},
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_partial_update(self, client):
        """Add a new value to an existing key"""
        document = DocumentFactory(data={"color": ["red", "blue"], "state": ["ma"]})
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/data/state/",
            {"values": ["nj"]},
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert sorted(document.data["state"]) == sorted(["ma", "nj"])

    def test_partial_update_new(self, client, document):
        """Add a new value to non existing key"""
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/data/state/",
            {"values": ["nj", "ca"]},
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert sorted(document.data["state"]) == sorted(["nj", "ca"])

    def test_partial_update_remove(self, client):
        """Remove a value from an existing key"""
        document = DocumentFactory(data={"color": ["red", "blue"], "state": ["ma"]})
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/data/color/",
            {"remove": ["red"]},
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert document.data["color"] == ["blue"]

    def test_partial_update_add_remove(self, client):
        """Add and remove values from an existing key"""
        document = DocumentFactory(data={"color": ["red", "blue"], "state": ["ma"]})
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/data/color/",
            {"values": ["green"], "remove": ["red"]},
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert sorted(document.data["color"]) == sorted(["blue", "green"])

    def test_partial_update_remove_all(self, client):
        """Removing all values removes the key"""
        document = DocumentFactory(data={"color": ["red", "blue"], "state": ["ma"]})
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/data/color/",
            {"remove": ["red", "blue"]},
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert "color" not in document.data

    def test_partial_update_duplicate(self, client):
        """Add an existing value to an existing key"""
        document = DocumentFactory(data={"color": ["red", "blue"], "state": ["ma"]})
        client.force_authenticate(user=document.user)
        response = client.patch(
            f"/api/documents/{document.pk}/data/state/",
            {"values": ["nj", "ma"]},
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK
        document.refresh_from_db()
        assert sorted(document.data["state"]) == sorted(["ma", "nj"])

    def test_destroy(self, client):
        """Remove a key"""
        document = DocumentFactory(data={"color": ["red", "blue"], "state": ["ma"]})
        client.force_authenticate(user=document.user)
        response = client.delete(f"/api/documents/{document.pk}/data/state/")
        assert response.status_code == status.HTTP_204_NO_CONTENT
        document.refresh_from_db()
        self._compare_json(document.data, {"color": ["red", "blue"]})


@pytest.mark.django_db()
class TestRedactionAPI:
    def test_create(self, client, mocker):
        """Create multiple redactions"""
        mock_redact = mocker.patch("documentcloud.documents.views.redact")
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)
        data = [
            {"y1": 0.1, "x1": 0.1, "x2": 0.2, "y2": 0.2, "page_number": 0},
            {"y1": 0.3, "x1": 0.3, "x2": 0.4, "y2": 0.4, "page_number": 1},
        ]
        response = client.post(
            f"/api/documents/{document.pk}/redactions/", data, format="json"
        )
        assert response.status_code == status.HTTP_201_CREATED
        mock_redact.delay.assert_called_once_with(document.pk, document.user_id, data)

    def test_create_anonymous(self, client):
        """You cannot create redactions if you are not logged in"""
        document = DocumentFactory(page_count=2)
        data = [
            {"y1": 0.1, "x1": 0.1, "x2": 0.2, "y2": 0.2, "page_number": 0},
            {"y1": 0.3, "x1": 0.3, "x2": 0.4, "y2": 0.4, "page_number": 1},
        ]
        response = client.post(
            f"/api/documents/{document.pk}/redactions/", data, format="json"
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_create_no_view(self, client, user):
        """You cannot create redactions on documents you cannot view"""
        document = DocumentFactory(page_count=2, access=Access.private)
        client.force_authenticate(user=user)
        data = [
            {"y1": 0.1, "x1": 0.1, "x2": 0.2, "y2": 0.2, "page_number": 0},
            {"y1": 0.3, "x1": 0.3, "x2": 0.4, "y2": 0.4, "page_number": 1},
        ]
        response = client.post(
            f"/api/documents/{document.pk}/redactions/", data, format="json"
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_create_no_edit(self, client, user):
        """You cannot create redactions on documents you cannot edit"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=user)
        data = [
            {"y1": 0.1, "x1": 0.1, "x2": 0.2, "y2": 0.2, "page_number": 0},
            {"y1": 0.3, "x1": 0.3, "x2": 0.4, "y2": 0.4, "page_number": 1},
        ]
        response = client.post(
            f"/api/documents/{document.pk}/redactions/", data, format="json"
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_create_bad_page(self, client):
        """You cannot create redactions on pages that don't exist"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)
        data = [
            {"y1": 0.1, "x1": 0.1, "x2": 0.2, "y2": 0.2, "page_number": 0},
            {"y1": 0.3, "x1": 0.3, "x2": 0.4, "y2": 0.4, "page_number": 2},
        ]
        response = client.post(
            f"/api/documents/{document.pk}/redactions/", data, format="json"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_create_bad_shape(self, client):
        """You cannot create redactions with bad dimensions"""
        document = DocumentFactory(page_count=2)
        client.force_authenticate(user=document.user)
        data = [
            {"y1": 0.3, "x1": 0.1, "x2": 0.2, "y2": 0.2, "page_number": 0},
            {"y1": 0.3, "x1": 0.5, "x2": 0.4, "y2": 0.4, "page_number": 1},
        ]
        response = client.post(
            f"/api/documents/{document.pk}/redactions/", data, format="json"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db()
class TestEntityAPI:
    def test_create(self, client, mocker):
        """Create the entities"""
        document = DocumentFactory(access=Access.private)
        extract_entities = mocker.patch(
            "documentcloud.documents.views.extract_entities.delay"
        )
        client.force_authenticate(user=document.user)
        response = client.post(f"/api/documents/{document.pk}/legacy_entities_2/")
        run_commit_hooks()
        assert response.status_code == status.HTTP_200_OK
        extract_entities.assert_called_once_with(document.pk)

    def test_create_404(self, client, user):
        """Return a 404 if the user cannot view the document"""
        document = DocumentFactory(access=Access.private)
        client.force_authenticate(user=user)
        response = client.post(f"/api/documents/{document.pk}/legacy_entities_2/")
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_create_403(self, client, document, user):
        """Return a 403 if the user cannot edit the document"""
        client.force_authenticate(user=user)
        response = client.post(f"/api/documents/{document.pk}/legacy_entities_2/")
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_delete(self, client):
        document = DocumentFactory(access=Access.private)
        EntityOccurrenceFactory(document=document)
        client.force_authenticate(user=document.user)
        assert document.legacy_entities_2.count() == 1
        response = client.delete(f"/api/documents/{document.pk}/legacy_entities_2/")
        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert document.legacy_entities_2.count() == 0


@pytest.mark.django_db()
class TestOEmbed:
    def test_oembed(self, client, note):
        """Test oEmbed endpoints"""
        doc_url = "https://www.documentcloud.org" + note.document.get_absolute_url()
        page_url = f"{doc_url}#document/p{note.page_number}"
        note_url = f"{page_url}/a{note.pk}"

        urls = [doc_url, page_url, note_url]

        for url in urls:
            response = client.get("/api/oembed/", {"url": url})
            assert response.status_code == status.HTTP_200_OK
