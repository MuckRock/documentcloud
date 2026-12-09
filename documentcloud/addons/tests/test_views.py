# Django
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status

# Standard Library
from datetime import timedelta

# Third Party
import pytest

# DocumentCloud
from documentcloud.addons.models import AddOn, AddOnRun
from documentcloud.addons.serializers import AddOnRunSerializer, AddOnSerializer
from documentcloud.addons.tests.factories import (
    AddOnEventFactory,
    AddOnFactory,
    AddOnRunFactory,
)
from documentcloud.documents.choices import Access
from documentcloud.users.tests.factories import UserFactory

SCRATCH = {"seen": ["a", "b", "c"]}


def selects_scratch(queries):
    """Whether any captured query read the add-on event scratch column"""
    for query in queries:
        if '"addons_addonevent"."scratch"' in query["sql"]:
            return True
    return False


@pytest.mark.django_db()
class TestAddOnAPI:
    def test_list(self, client):
        """List add-ons"""
        user = UserFactory()
        viewable = [
            AddOnFactory(access=Access.public),
            AddOnFactory(github_account__user=user, access=Access.private),
            AddOnFactory(organization=user.organization, access=Access.organization),
        ]
        non_viewable = [
            AddOnFactory(access=Access.private),
            AddOnFactory(access=Access.organization),
        ]
        client.force_authenticate(user=user)
        response = client.get("/api/addons/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        pks = [r["id"] for r in response_json["results"]]
        assert all(a.pk in pks for a in viewable)
        assert all(a.pk not in pks for a in non_viewable)

    def test_create(self, client):
        """No creating add-ons through the API"""
        user = UserFactory(is_staff=True)
        client.force_authenticate(user=user)
        response = client.post(
            "/api/addons/",
            {
                "name": "Test AddOn",
                "repository": "example/repo",
                "parameters": [{"name": "param1", "type": "text"}],
            },
            format="json",
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_retrieve(self, client):
        """Test retrieving a new add-on"""
        addon = AddOnFactory()
        client.force_authenticate(user=addon.user)
        response = client.get(f"/api/addons/{addon.pk}/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        serializer = AddOnSerializer(addon)
        assert response_json == serializer.data

    def test_update(self, client):
        """Test updating an add-on"""
        addon = AddOnFactory()
        client.force_authenticate(user=addon.user)
        response = client.patch(
            f"/api/addons/{addon.pk}/", {"organization": addon.user.organization.pk}
        )
        assert response.status_code == status.HTTP_200_OK
        addon.refresh_from_db()
        assert addon.organization == addon.user.organization

    def test_update_bad_org(self, client, organization):
        """You may only set an add-on org to an org you belong to"""
        addon = AddOnFactory()
        client.force_authenticate(user=addon.user)
        response = client.patch(
            f"/api/addons/{addon.pk}/", {"organization": organization}
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_update_bad_user(self, client, user):
        """You may only update `active` if you are not the owner of the add-on"""
        addon = AddOnFactory(access=Access.public)
        assert addon.organization != user.organization
        client.force_authenticate(user=user)
        response = client.patch(
            f"/api/addons/{addon.pk}/", {"organization": user.organization.pk}
        )
        assert response.status_code == status.HTTP_200_OK
        addon.refresh_from_db()
        assert addon.organization != user.organization

    def test_update_activate(self, client, user):
        """The non-owner may update `active`"""
        addon = AddOnFactory(access=Access.public)
        client.force_authenticate(user=user)
        response = client.patch(f"/api/addons/{addon.pk}/", {"active": True})
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["active"]

    def test_destroy(self, client):
        """Test destroying an add-on"""
        addon = AddOnFactory()
        client.force_authenticate(user=addon.user)
        response = client.delete(f"/api/addons/{addon.pk}/")
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert AddOn.objects.filter(pk=addon.pk).exists()


@pytest.mark.django_db()
class TestAddOnRunAPI:
    def test_list(self, client):
        """List add-on runs"""
        size = 10
        user = UserFactory(is_staff=True)
        client.force_authenticate(user=user)
        AddOnRunFactory.create_batch(size, user=user)
        response = client.get("/api/addon_runs/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert len(response_json["results"]) == size

    def test_list_ordering(self, client):
        """List add-on runs"""
        size = 10
        user = UserFactory(is_staff=True)
        client.force_authenticate(user=user)
        for i in range(size):
            AddOnRunFactory.create(
                created_at=timezone.now() - timedelta(days=i), user=user
            )
        response = client.get("/api/addon_runs/", {"ordering": "created_at"})
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert response_json["results"] == sorted(
            response_json["results"], key=lambda r: r["created_at"]
        )

        response = client.get("/api/addon_runs/", {"ordering": "-created_at"})
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        assert response_json["results"] == sorted(
            response_json["results"], key=lambda r: r["created_at"], reverse=True
        )

    def test_create(self, client):
        """Test creating a new add-on run"""
        addon = AddOnFactory()
        client.force_authenticate(user=addon.user)
        parameters = {"name": "foobar"}
        response = client.post(
            "/api/addon_runs/",
            {"addon": addon.pk, "parameters": parameters},
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED
        response_json = response.json()
        assert AddOnRun.objects.filter(uuid=response_json["uuid"]).exists()

    def test_create_missing_parameters(self, client):
        """Test creating a new add-on run missing the parameters"""
        addon = AddOnFactory()
        client.force_authenticate(user=addon.user)
        response = client.post("/api/addon_runs/", {"addon": addon.pk}, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_create_parameters_invalid(self, client):
        """Test creating a new add-on run with invalid parameters"""
        addon = AddOnFactory()
        client.force_authenticate(user=addon.user)
        parameters = {"foo": "foobar"}
        response = client.post(
            "/api/addon_runs/",
            {"addon": addon.pk, "parameters": parameters},
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_create_parameters_draft7_schema(self, client):
        """Add-on schemas without $schema are validated as Draft 7"""
        # Array-form items is valid Draft 7 but an invalid Draft 2020-12 schema
        addon = AddOnFactory(
            parameters={
                "type": "object",
                "properties": {
                    "pair": {"type": "array", "items": [{"type": "string"}]}
                },
            }
        )
        client.force_authenticate(user=addon.user)
        response = client.post(
            "/api/addon_runs/",
            {"addon": addon.pk, "parameters": {"pair": ["a"]}},
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED
        response = client.post(
            "/api/addon_runs/",
            {"addon": addon.pk, "parameters": {"pair": [1]}},
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_retrieve(self, client):
        """Test retrieving a add-on run"""
        run = AddOnRunFactory()
        client.force_authenticate(user=run.user)
        response = client.get(f"/api/addon_runs/{run.uuid}/")
        assert response.status_code == status.HTTP_200_OK
        response_json = response.json()
        serializer = AddOnRunSerializer(run)
        assert response_json == serializer.data
        assert "presigned_url" not in response_json
        assert response_json["file_url"] is None

    def test_retrieve_upload_file(self, client):
        """Test retrieving a add-on run with the intent to upload a file"""
        run = AddOnRunFactory()
        client.force_authenticate(user=run.user)
        response = client.get(f"/api/addon_runs/{run.uuid}/?upload_file=example.csv")
        assert response.status_code == status.HTTP_200_OK
        assert "presigned_url" in response.json()

    def test_retrieve_download_file(self, client, mocker):
        """Test retrieving a add-on run with an available file"""
        mocker.patch(
            "documentcloud.common.environment.storage.get_expires_at",
            return_value=timezone.now() + timedelta(days=5),
        )
        run = AddOnRunFactory(file_name="example.csv")
        client.force_authenticate(user=run.user)
        response = client.get(f"/api/addon_runs/{run.uuid}/")
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["file_url"] is not None

    def test_update(self, client):
        """Test updating a add-on run"""
        run = AddOnRunFactory()
        client.force_authenticate(user=run.user)
        progress = 50
        response = client.patch(f"/api/addon_runs/{run.uuid}/", {"progress": progress})
        assert response.status_code == status.HTTP_200_OK
        run.refresh_from_db()
        assert run.progress == progress

    def test_update_rate(self, client):
        """Test updating a add-on run"""
        run = AddOnRunFactory()
        client.force_authenticate(user=run.user)
        response = client.patch(
            f"/api/addon_runs/{run.uuid}/", {"rating": 1, "comment": "Great!"}
        )
        assert response.status_code == status.HTTP_200_OK
        run.refresh_from_db()
        assert run.rating == 1
        assert run.comment == "Great!"

    def test_update_rate_bad(self, client):
        """Rating must be -1, 0 or 1"""
        run = AddOnRunFactory()
        client.force_authenticate(user=run.user)
        response = client.patch(
            f"/api/addon_runs/{run.uuid}/", {"rating": 2, "comment": "Great!"}
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_update_bad_progress(self, client):
        """Progress must be between 0 and 100"""
        run = AddOnRunFactory()
        client.force_authenticate(user=run.user)
        progress = 150
        response = client.patch(f"/api/addon_runs/{run.uuid}/", {"progress": progress})
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_update_no_addon(self, client):
        """You may not update the add-on"""
        run = AddOnRunFactory()
        addon = AddOnFactory()
        client.force_authenticate(user=run.user)
        response = client.patch(f"/api/addon_runs/{run.uuid}/", {"addon": addon.pk})
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_destroy(self, client, mocker):
        """Destroying an addon run cancels it"""
        cancel = mocker.patch("documentcloud.addons.views.cancel.delay")
        run = AddOnRunFactory()
        client.force_authenticate(user=run.user)
        response = client.delete(f"/api/addon_runs/{run.uuid}/")
        assert response.status_code == status.HTTP_204_NO_CONTENT
        cancel.assert_called_once()

    def test_filter_site(self, client):
        """Filter runs by event parameters.site"""
        user = UserFactory()
        site = "https://www.example.com"
        matching_event = AddOnEventFactory(
            user=user, parameters={"site": site, "selector": "*"}
        )
        other_event = AddOnEventFactory(
            user=user, parameters={"site": "https://www.other.com"}
        )
        no_site_event = AddOnEventFactory(user=user, parameters={"selector": "*"})
        matching_run = AddOnRunFactory(user=user, event=matching_event)
        AddOnRunFactory(user=user, event=other_event)
        AddOnRunFactory(user=user, event=no_site_event)
        AddOnRunFactory(user=user, event=None)
        client.force_authenticate(user=user)
        response = client.get("/api/addon_runs/", {"site": site})
        assert response.status_code == status.HTTP_200_OK
        uuids = [r["uuid"] for r in response.json()["results"]]
        assert uuids == [str(matching_run.uuid)]

    def test_filter_site_absent_is_noop(self, client):
        """Omitting the site filter returns all viewable runs"""
        user = UserFactory()
        with_site = AddOnEventFactory(
            user=user, parameters={"site": "https://www.example.com"}
        )
        without_site = AddOnEventFactory(user=user, parameters={})
        AddOnRunFactory(user=user, event=with_site)
        AddOnRunFactory(user=user, event=without_site)
        AddOnRunFactory(user=user, event=None)
        client.force_authenticate(user=user)
        response = client.get("/api/addon_runs/")
        assert response.status_code == status.HTTP_200_OK
        assert len(response.json()["results"]) == 3

    def test_filter_domain(self, client):
        """Filter runs by the origin of the event's parameters.site"""
        user = UserFactory()
        matching_event = AddOnEventFactory(
            user=user,
            parameters={
                "site": "https://www.nifc.gov/fire-information/statistics/wildfires",
                "selector": "*",
            },
        )
        other_event = AddOnEventFactory(
            user=user, parameters={"site": "https://www.other.com/path"}
        )
        no_site_event = AddOnEventFactory(user=user, parameters={"selector": "*"})
        matching_run = AddOnRunFactory(user=user, event=matching_event)
        AddOnRunFactory(user=user, event=other_event)
        AddOnRunFactory(user=user, event=no_site_event)
        AddOnRunFactory(user=user, event=None)
        client.force_authenticate(user=user)
        # the origin matches regardless of path
        response = client.get("/api/addon_runs/", {"domain": "https://www.nifc.gov"})
        assert response.status_code == status.HTTP_200_OK
        uuids = [r["uuid"] for r in response.json()["results"]]
        assert uuids == [str(matching_run.uuid)]
        # a bare host and a mismatched scheme do not match
        for domain in ("www.nifc.gov", "http://www.nifc.gov"):
            response = client.get("/api/addon_runs/", {"domain": domain})
            assert response.status_code == status.HTTP_200_OK
            assert response.json()["results"] == [], domain

    def test_filter_domain_no_partial_host_match(self, client):
        """The domain filter matches whole origins, not substrings"""
        user = UserFactory()
        event = AddOnEventFactory(
            user=user, parameters={"site": "https://www.nifc.gov.evil.com/path"}
        )
        AddOnRunFactory(user=user, event=event)
        client.force_authenticate(user=user)
        response = client.get("/api/addon_runs/", {"domain": "https://www.nifc.gov"})
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["results"] == []

    def test_list_expand_query_count(self, client, django_assert_max_num_queries):
        """
        Expanding addon+event must not scale queries with the number of runs.
        Query count stays flat (the run's addon/github_account/event are
        select_related'd and get_active reads a cached PK set).

        An upper bound rather than an exact count: the paginator differs by API
        version, and only the 2.0 cursor paginator skips the count query.
        """
        user = UserFactory(is_staff=True)
        client.force_authenticate(user=user)
        url = "/api/addon_runs/?expand=addon,event&per_page=100"

        for expected_count in range(1, 11):
            AddOnRunFactory(user=user, addon=AddOnFactory())
            with django_assert_max_num_queries(7):
                response = client.get(url)
            assert response.status_code == status.HTTP_200_OK
            assert len(response.json()["results"]) == expected_count


@pytest.mark.django_db()
class TestAddOnEventAPI:
    def test_filter_site(self, client):
        """Filter events by parameters.site"""
        user = UserFactory()
        site = "https://www.example.com"
        matching = AddOnEventFactory(
            user=user, parameters={"site": site, "selector": "*"}
        )
        AddOnEventFactory(
            user=user, parameters={"site": "https://www.other.com", "selector": "*"}
        )
        AddOnEventFactory(user=user, parameters={"selector": "*"})
        client.force_authenticate(user=user)
        response = client.get("/api/addon_events/", {"site": site})
        assert response.status_code == status.HTTP_200_OK
        ids = [r["id"] for r in response.json()["results"]]
        assert ids == [matching.pk]

    def test_filter_site_absent_is_noop(self, client):
        """Omitting the site filter returns all viewable events"""
        user = UserFactory()
        AddOnEventFactory(user=user, parameters={"site": "https://www.example.com"})
        AddOnEventFactory(user=user, parameters={})
        client.force_authenticate(user=user)
        response = client.get("/api/addon_events/")
        assert response.status_code == status.HTTP_200_OK
        assert len(response.json()["results"]) == 2

    def test_filter_site_no_match(self, client):
        """A site filter that matches nothing returns an empty list"""
        user = UserFactory()
        AddOnEventFactory(user=user, parameters={"site": "https://www.example.com"})
        AddOnEventFactory(user=user, parameters={})
        client.force_authenticate(user=user)
        response = client.get(
            "/api/addon_events/", {"site": "https://nope.example.com"}
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["results"] == []

    def test_filter_domain(self, client):
        """Filter events by the origin of their parameters.site"""
        user = UserFactory()
        matching = AddOnEventFactory(
            user=user,
            parameters={
                "site": "https://www.nifc.gov/fire-information/statistics/wildfires",
                "selector": "*",
            },
        )
        AddOnEventFactory(user=user, parameters={"site": "https://www.other.com/path"})
        AddOnEventFactory(user=user, parameters={"selector": "*"})
        client.force_authenticate(user=user)
        response = client.get("/api/addon_events/", {"domain": "https://www.nifc.gov"})
        assert response.status_code == status.HTTP_200_OK
        ids = [r["id"] for r in response.json()["results"]]
        assert ids == [matching.pk]
        # a bare host and a mismatched scheme do not match
        for domain in ("www.nifc.gov", "http://www.nifc.gov"):
            response = client.get("/api/addon_events/", {"domain": domain})
            assert response.status_code == status.HTTP_200_OK
            assert response.json()["results"] == [], domain

    def test_filter_message(self, client):
        """Filter runs by message"""
        user = UserFactory()
        matching_run = AddOnRunFactory(user=user, message="data changed")
        AddOnRunFactory(user=user, message="no changes detected")
        AddOnRunFactory(user=user, message="")
        client.force_authenticate(user=user)
        response = client.get("/api/addon_runs/", {"message": "data changed"})
        assert response.status_code == status.HTTP_200_OK
        uuids = [r["uuid"] for r in response.json()["results"]]
        assert uuids == [str(matching_run.uuid)]

    def test_filter_message_absent_is_noop(self, client):
        """Omitting the message filter returns all viewable runs"""
        user = UserFactory()
        AddOnRunFactory(user=user, message="data changed")
        AddOnRunFactory(user=user, message="no changes detected")
        AddOnRunFactory(user=user, message="")
        client.force_authenticate(user=user)
        response = client.get("/api/addon_runs/")
        assert response.status_code == status.HTTP_200_OK
        assert len(response.json()["results"]) == 3

    def test_default_not_dismissed(self):
        """A newly created event is not dismissed"""
        event = AddOnEventFactory()
        assert event.dismissed is False

    def test_dismissed_in_serializer(self, client):
        """The dismissed field is exposed on the event"""
        event = AddOnEventFactory()
        client.force_authenticate(user=event.user)
        response = client.get(f"/api/addon_events/{event.pk}/")
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["dismissed"] is False

    def test_dismiss(self, client):
        """The owner can dismiss their event"""
        event = AddOnEventFactory(dismissed=False)
        client.force_authenticate(user=event.user)
        response = client.patch(
            f"/api/addon_events/{event.pk}/", {"dismissed": True}, format="json"
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["dismissed"] is True
        event.refresh_from_db()
        assert event.dismissed is True

    def test_undismiss(self, client):
        """The owner can un-dismiss their event"""
        event = AddOnEventFactory(dismissed=True)
        client.force_authenticate(user=event.user)
        response = client.patch(
            f"/api/addon_events/{event.pk}/", {"dismissed": False}, format="json"
        )
        assert response.status_code == status.HTTP_200_OK
        event.refresh_from_db()
        assert event.dismissed is False

    def test_dismiss_non_owner(self, client):
        """A non-owner can't see the event, so the patch 404s and nothing changes"""
        event = AddOnEventFactory(dismissed=False)
        other = UserFactory()
        client.force_authenticate(user=other)
        response = client.patch(
            f"/api/addon_events/{event.pk}/", {"dismissed": True}, format="json"
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND
        event.refresh_from_db()
        assert event.dismissed is False

    def test_filter_dismissed_false(self, client):
        """?dismissed=false returns only non-dismissed events"""
        user = UserFactory()
        visible = AddOnEventFactory(user=user, dismissed=False)
        AddOnEventFactory(user=user, dismissed=True)
        client.force_authenticate(user=user)
        response = client.get("/api/addon_events/", {"dismissed": "false"})
        assert response.status_code == status.HTTP_200_OK
        ids = [r["id"] for r in response.json()["results"]]
        assert ids == [visible.pk]

    def test_filter_dismissed_true(self, client):
        """?dismissed=true returns only dismissed events"""
        user = UserFactory()
        AddOnEventFactory(user=user, dismissed=False)
        dismissed = AddOnEventFactory(user=user, dismissed=True)
        client.force_authenticate(user=user)
        response = client.get("/api/addon_events/", {"dismissed": "true"})
        assert response.status_code == status.HTTP_200_OK
        ids = [r["id"] for r in response.json()["results"]]
        assert ids == [dismissed.pk]

    def test_filter_dismissed_absent_is_noop(self, client):
        """Omitting the dismissed filter returns all viewable events"""
        user = UserFactory()
        AddOnEventFactory(user=user, dismissed=False)
        AddOnEventFactory(user=user, dismissed=True)
        client.force_authenticate(user=user)
        response = client.get("/api/addon_events/")
        assert response.status_code == status.HTTP_200_OK
        assert len(response.json()["results"]) == 2


@pytest.mark.django_db()
class TestAddOnEventScratch:
    """Scratch is only returned and loaded by the add-on event detail endpoint"""

    @pytest.mark.parametrize("expand", ["event", "addon,event", "~all"])
    def test_run_list_expand_event_omits_scratch(self, client, expand):
        """Expanded events on listed runs neither return nor load scratch"""
        user = UserFactory()
        event = AddOnEventFactory(user=user, scratch=SCRATCH)
        AddOnRunFactory(user=user, event=event)
        client.force_authenticate(user=user)
        with CaptureQueriesContext(connection) as context:
            response = client.get("/api/addon_runs/", {"expand": expand})
        assert response.status_code == status.HTTP_200_OK
        results = response.json()["results"]
        assert len(results) == 1
        assert "scratch" not in results[0]["event"]
        assert not selects_scratch(context.captured_queries)

    def test_run_retrieve_expand_event_omits_scratch(self, client):
        """An expanded event on a single run neither returns nor loads scratch"""
        user = UserFactory()
        event = AddOnEventFactory(user=user, scratch=SCRATCH)
        run = AddOnRunFactory(user=user, event=event)
        client.force_authenticate(user=user)
        with CaptureQueriesContext(connection) as context:
            response = client.get(f"/api/addon_runs/{run.uuid}/", {"expand": "event"})
        assert response.status_code == status.HTTP_200_OK
        assert "scratch" not in response.json()["event"]
        assert not selects_scratch(context.captured_queries)

    def test_event_list_omits_scratch(self, client):
        """The events list neither returns nor loads scratch"""
        user = UserFactory()
        AddOnEventFactory(user=user, scratch=SCRATCH)
        client.force_authenticate(user=user)
        with CaptureQueriesContext(connection) as context:
            response = client.get("/api/addon_events/")
        assert response.status_code == status.HTTP_200_OK
        results = response.json()["results"]
        assert len(results) == 1
        assert "scratch" not in results[0]
        assert not selects_scratch(context.captured_queries)

    def test_event_retrieve_returns_scratch(self, client):
        """The event detail endpoint is the only one that returns and loads scratch"""
        event = AddOnEventFactory(scratch=SCRATCH)
        client.force_authenticate(user=event.user)
        with CaptureQueriesContext(connection) as context:
            response = client.get(f"/api/addon_events/{event.pk}/")
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["scratch"] == SCRATCH
        assert selects_scratch(context.captured_queries)

    def test_event_list_query_count(self, client):
        """Listing events must not run a query per event to load scratch"""
        user = UserFactory()
        client.force_authenticate(user=user)
        AddOnEventFactory(user=user, scratch=SCRATCH)
        client.get("/api/addon_events/")  # Warm up one-time queries before measuring
        with CaptureQueriesContext(connection) as context:
            client.get("/api/addon_events/")
        baseline = len(context.captured_queries)
        AddOnEventFactory.create_batch(4, user=user, scratch=SCRATCH)
        with CaptureQueriesContext(connection) as context:
            response = client.get("/api/addon_events/")
        assert len(response.json()["results"]) == 5
        assert len(context.captured_queries) == baseline
