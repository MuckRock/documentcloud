# Django
from django.conf import settings
from django.utils.translation import gettext_lazy as _
from rest_framework import exceptions, serializers

# Third Party
from drf_spectacular.utils import extend_schema_field
from rest_flex_fields.serializers import FlexFieldsModelSerializer

# DocumentCloud
from documentcloud.documents.fields import ChoiceField
from documentcloud.documents.models import Document
from documentcloud.drf_bulk.serializers import BulkListSerializer
from documentcloud.projects.choices import CollaboratorAccess
from documentcloud.projects.models import Collaboration, Project, ProjectMembership
from documentcloud.users.models import User


class ProjectSerializer(serializers.ModelSerializer):
    edit_access = serializers.SerializerMethodField(
        label=_("Edit Access"),
        read_only=True,
        help_text=_("Does the current user have edit access to this project"),
    )
    add_remove_access = serializers.SerializerMethodField(
        label=_("Add/Remove Access"),
        read_only=True,
        help_text=_(
            "Does the current user have permissions to add and remove documents "
            "to this project"
        ),
    )
    pinned_w = serializers.BooleanField(
        label=_("Pinned"),
        default=False,
        write_only=True,
        help_text=_("Show this project in the sidebar"),
    )
    pinned = serializers.SerializerMethodField(
        label=_("Pined"), help_text=_("Show this project in the sidebar")
    )

    class Meta:
        model = Project
        fields = [
            "id",
            "created_at",
            "description",
            "edit_access",
            "add_remove_access",
            "private",
            "slug",
            "title",
            "updated_at",
            "user",
            "pinned",
            "pinned_w",
        ]
        extra_kwargs = {
            "created_at": {"read_only": True},
            "description": {"required": False, "max_length": 1000},
            "private": {"required": False},
            "slug": {"read_only": True},
            "updated_at": {"read_only": True},
            "user": {"read_only": True},
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        view = self.context.get("view")
        request = self.context.get("request")

        pinned_w = self.fields.pop("pinned_w", None)
        # for updates which include setting pinned
        # change the pinned field to the writable pinned field
        if (
            pinned_w is not None
            and view
            and view.action in ("update", "partial_update")
            and hasattr(self, "initial_data")
            and "pinned" in self.initial_data
        ):
            self.fields["pinned"] = pinned_w

    @extend_schema_field(serializers.BooleanField())
    def get_edit_access(self, obj):
        request = self.context.get("request")
        if not request:
            return False
        # check if we have precomputed is_admin for performance reasons
        if hasattr(obj, "is_admin"):
            return obj.is_admin
        else:
            return request.user.has_perm("projects.change_project_all", obj)

    @extend_schema_field(serializers.BooleanField())
    def get_add_remove_access(self, obj):
        request = self.context.get("request")
        if not request:
            return False
        # check if we have precomputed is_editor for performance reasons
        if hasattr(obj, "is_editor"):
            return obj.is_editor
        else:
            return request.user.has_perm("projects.add_remove_project", obj)

    @extend_schema_field(serializers.BooleanField())
    def get_pinned(self, obj):

        if hasattr(obj, "pinned"):
            # pre calculate pinned for efficiency
            return obj.pinned

        request = self.context.get("request")
        if not request:
            return False

        if request.user.is_anonymous:
            return False

        return request.user.pinned_projects.filter(pk=obj.pk).exists()


class ProjectMembershipSerializer(FlexFieldsModelSerializer):
    class Meta:
        model = ProjectMembership
        list_serializer_class = BulkListSerializer
        update_lookup_field = "document"
        fields = ["document", "edit_access"]
        extra_kwargs = {
            "document": {
                "queryset": Document.objects.none(),
                "style": {"base_template": "input.html"},
            },
            "edit_access": {"default": None},
        }
        expandable_fields = {
            "document": ("documentcloud.documents.DocumentSerializer", {})
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        view = self.context.get("view")
        if request and request.user and "document" in self.fields:
            self.fields["document"].queryset = Document.objects.get_viewable(
                request.user
            )
        if view and "document_id" in view.kwargs and "document" in self.fields:
            self.fields["document"].required = False

    def validate_document(self, value):
        if (
            # if bulk update, will be a query set, we do not need to validate
            # if creation, will be None, do not need to validate
            isinstance(self.instance, ProjectMembership)
            and self.instance.document != value
        ):
            raise serializers.ValidationError("You may not update `document`")

        view = self.context.get("view")
        project = Project.objects.get(pk=view.kwargs["project_pk"])
        if not self.instance and project.documents.filter(pk=value.pk).exists():
            raise serializers.ValidationError(
                f"You may not add document {value.pk} to this project more than once"
            )

        return value

    def validate(self, attrs):
        request = self.context.get("request")
        if isinstance(self.instance, ProjectMembership):
            document = self.instance.document
        else:
            document = attrs["document"]

        edit_access = attrs.get("edit_access")
        can_share = request.user.has_perm("documents.share_document", document)
        # if edit access is not set, default to sharing if you have permission to
        if edit_access is None:
            attrs["edit_access"] = can_share
        # if explicitly set to true, check permissions
        elif edit_access is True and not can_share:
            raise exceptions.PermissionDenied(
                "You may only set `edit_access` to true if you have permission "
                "to share `document`"
            )
        return attrs


class CollaborationSerializer(FlexFieldsModelSerializer):
    user = serializers.PrimaryKeyRelatedField(
        label=_("User"),
        queryset=User.objects.all(),
        required=False,
        help_text=_(
            "The ID of the user you wish to add as a collaborator. "
            "Either this or `email` is required on creation."
        ),
    )
    email = serializers.SlugRelatedField(
        label=_("Email"),
        slug_field="email",
        write_only=True,
        required=False,
        queryset=User.objects.all(),
        help_text=_(
            "The email address of the user you wish to add as a collaborator. "
            "Either this or `user` is required on creation."
        ),
        error_messages={
            **serializers.SlugRelatedField.default_error_messages,
            "does_not_exist": _(
                "No user with the {slug_name} {value} was found. Please check the "
                "email, or ask the user to "
                f'<a href="{settings.SQUARELET_URL}/accounts/signup/'
                '?intent=documentcloud">first register for a free account here</a> '
                "and then log in to DocumentCloud once, and then this error should "
                "resolve."
            ),
        },
    )
    access = ChoiceField(
        CollaboratorAccess,
        default=CollaboratorAccess.view,
        help_text=Collaboration._meta.get_field("access").help_text,
    )

    class Meta:
        model = Collaboration
        fields = ["user", "email", "access"]
        expandable_fields = {"user": ("documentcloud.users.UserSerializer", {})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            self.fields["user"].queryset = User.objects.get_viewable(request.user)

    def validate_access(self, value):
        """Disallow demoting the last admin"""
        view = self.context.get("view")
        project = Project.objects.get(pk=view.kwargs["project_pk"])
        admins = project.collaborators.filter(
            collaboration__access=CollaboratorAccess.admin
        )
        if (
            self.instance
            and value != CollaboratorAccess.admin
            and len(admins) == 1
            and self.instance.user in admins
        ):
            raise serializers.ValidationError(
                "You may not demote the only admin in a project"
            )

        return value

    def validate(self, attrs):
        """The user may be specified by either ID or email"""
        email_user = attrs.pop("email", None)
        user = attrs.get("user")
        if user and email_user and user != email_user:
            raise serializers.ValidationError(
                {"user": "`user` and `email` must refer to the same user"}
            )
        user = user or email_user

        if user is None:
            if not self.instance:
                raise serializers.ValidationError(
                    {"user": "You must specify either `user` or `email`"}
                )
            return attrs

        view = self.context.get("view")
        project = Project.objects.get(pk=view.kwargs["project_pk"])

        # on updates check that user does not change
        if self.instance and self.instance.user != user:
            raise serializers.ValidationError({"user": "You may not update `user`"})

        # check for duplicates on creation (instance is none implies creation)
        if not self.instance and project.collaborators.filter(pk=user.pk).exists():
            raise serializers.ValidationError(
                {
                    "user": f"You may not add user {user.name} as a collaborator "
                    "more than once"
                }
            )

        attrs["user"] = user
        return attrs
