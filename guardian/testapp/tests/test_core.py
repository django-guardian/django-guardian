from itertools import chain
from unittest.mock import patch

from django.apps import apps as django_apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.management import create_permissions
from django.contrib.auth.models import AnonymousUser, Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.template import Context, Template
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from guardian.conf import settings as guardian_settings
from guardian.core import ObjectPermissionChecker
from guardian.exceptions import NotUserNorGroup
from guardian.management import create_anonymous_user
from guardian.models import GroupObjectPermission, UserObjectPermission
from guardian.shortcuts import assign_perm
from guardian.testapp.models import (
    MixedGroupObjectPermission,
    Project,
    ProjectGroupObjectPermission,
    ProjectUserObjectPermission,
    ReverseMixedUserObjectPermission,
)
from guardian.testapp.tests.conf import delete_anonymous_user
from guardian.utils import evict_obj_perms_cache

auth_app = django_apps.get_app_config("auth")
User = get_user_model()


class CustomUserTests(TestCase):
    def test_create_anonymous_user(self):
        create_anonymous_user(object(), using="default")
        self.assertEqual(1, User.objects.all().count())
        anonymous = User.objects.all()[0]
        self.assertEqual(anonymous.username, guardian_settings.ANONYMOUS_USER_NAME)


class ObjectPermissionTestCase(TestCase):
    def setUp(self):
        self.group, created = Group.objects.get_or_create(name="jackGroup")
        self.user, created = User.objects.get_or_create(username="jack")
        self.user.groups.add(self.group)
        self.ctype = ContentType.objects.create(model="bar", app_label="fake-for-guardian-tests")
        self.ctype_qset = ContentType.objects.filter(model="bar", app_label="fake-for-guardian-tests")
        self.ctype_list = [self.ctype_qset.first()]
        self.anonymous_user = User.objects.get(username=guardian_settings.ANONYMOUS_USER_NAME)

    def get_permission(self, codename, app_label=None):
        qs = Permission.objects
        if app_label:
            qs = qs.filter(content_type__app_label=app_label)
        return Permission.objects.get(codename=codename)


class ObjectPermissionCheckerTest(ObjectPermissionTestCase):
    def setUp(self):
        super().setUp()
        # Required if MySQL backend is used :/
        create_permissions(auth_app, 1)

    def test_cache_for_queries_count(self):
        settings.DEBUG = True
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            checker = ObjectPermissionChecker(self.user)

            # has_perm on Checker should spawn only two queries plus one extra
            # for fetching the content type first time we check for specific
            # model and two more content types as there are additional checks
            # at get_user_obj_perms_model and get_group_obj_perms_model
            query_count = len(connection.queries)
            res = checker.has_perm("change_group", self.group)
            if "guardian.testapp" in settings.INSTALLED_APPS:
                expected = 5
            else:
                # TODO: This is strange, need to investigate; totally not sure
                # why there are more queries if testapp is not included
                expected = 11
            self.assertEqual(len(connection.queries), query_count + expected)

            # Checking again shouldn't spawn any queries
            query_count = len(connection.queries)
            res_new = checker.has_perm("change_group", self.group)
            self.assertEqual(res, res_new)
            self.assertEqual(len(connection.queries), query_count)

            # Checking for other permission but for Group object again
            # shouldn't spawn any query too
            query_count = len(connection.queries)
            checker.has_perm("delete_group", self.group)
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance should spawn 2 queries
            new_group = Group.objects.create(name="new-group")
            query_count = len(connection.queries)
            checker.has_perm("change_group", new_group)
            self.assertEqual(len(connection.queries), query_count + 2)

            # Checking for permission for other model should spawn 4 queries
            # every added direct relation adds one more query..
            # (again: content type and actual permissions for the object...
            query_count = len(connection.queries)
            checker.has_perm("change_user", self.user)
            self.assertEqual(len(connection.queries), query_count + 4)

        finally:
            settings.DEBUG = False

    def test_init(self):
        self.assertRaises(NotUserNorGroup, ObjectPermissionChecker, user_or_group=ContentType())
        self.assertRaises(NotUserNorGroup, ObjectPermissionChecker)

    def test_anonymous_user(self):
        user = AnonymousUser()
        check = ObjectPermissionChecker(user)
        # assert anonymous user has no object permissions at all for obj
        self.assertTrue([] == list(check.get_perms(self.ctype)))

    def assert_anonymous_checker_grants_nothing(self):
        check = ObjectPermissionChecker(AnonymousUser())
        check.prefetch_perms(ContentType.objects.filter(pk=self.ctype.pk))
        self.assertFalse(check.has_perm("change_contenttype", self.ctype))
        self.assertEqual(check.get_perms(self.ctype), [])
        self.assertEqual(list(check.get_user_perms(self.ctype)), [])
        self.assertEqual(list(check.get_group_perms(self.ctype)), [])

    def test_anonymous_user_support_disabled(self):
        # #1047: previously raised DoesNotExist looking up username=None
        with patch("guardian.conf.settings.ANONYMOUS_USER_NAME", None):
            self.assert_anonymous_checker_grants_nothing()

    def test_anonymous_user_row_missing(self):
        # #1047: previously raised DoesNotExist; perms are deleted with the row, so denying is accurate
        delete_anonymous_user()
        with self.assertLogs("guardian.utils", level="WARNING"):
            self.assert_anonymous_checker_grants_nothing()

    def test_superuser(self):
        user = User.objects.create(username="superuser", is_superuser=True)
        check = ObjectPermissionChecker(user)
        ctype = ContentType.objects.get_for_model(self.ctype)
        perms = sorted(chain(*Permission.objects.filter(content_type=ctype).values_list("codename")))
        self.assertEqual(perms, check.get_perms(self.ctype))
        for perm in perms:
            self.assertTrue(check.has_perm(perm, self.ctype))

    def test_not_active_superuser(self):
        user = User.objects.create(username="not_active_superuser", is_superuser=True, is_active=False)
        check = ObjectPermissionChecker(user)
        ctype = ContentType.objects.get_for_model(self.ctype)
        perms = sorted(chain(*Permission.objects.filter(content_type=ctype).values_list("codename")))
        self.assertEqual(check.get_perms(self.ctype), [])
        for perm in perms:
            self.assertFalse(check.has_perm(perm, self.ctype))

    def test_not_active_user(self):
        user = User.objects.create(username="notactive")
        assign_perm("change_contenttype", user, self.ctype)

        # new ObjectPermissionChecker is created for each User.has_perm call
        self.assertTrue(user.has_perm("change_contenttype", self.ctype))
        user.is_active = False
        self.assertFalse(user.has_perm("change_contenttype", self.ctype))

        # use on one checker only (as user's is_active attr should be checked
        # before try to use cache
        user = User.objects.create(username="notactive-cache")
        assign_perm("change_contenttype", user, self.ctype)

        check = ObjectPermissionChecker(user)
        self.assertTrue(check.has_perm("change_contenttype", self.ctype))
        user.is_active = False
        self.assertFalse(check.has_perm("change_contenttype", self.ctype))

    def test_get_perms(self):
        group = Group.objects.create(name="group")
        obj1 = ContentType.objects.create(model="foo", app_label="guardian-tests")
        obj2 = ContentType.objects.create(model="bar", app_label="guardian-tests")

        assign_perms = {
            group: ("change_group", "delete_group"),
            obj1: ("change_contenttype", "delete_contenttype"),
            obj2: ("delete_contenttype",),
        }

        check = ObjectPermissionChecker(self.user)

        for obj, perms in assign_perms.items():
            for perm in perms:
                UserObjectPermission.objects.assign_perm(perm, self.user, obj)
            self.assertEqual(sorted(perms), sorted(check.get_perms(obj)))

        check = ObjectPermissionChecker(self.group)

        for obj, perms in assign_perms.items():
            for perm in perms:
                GroupObjectPermission.objects.assign_perm(perm, self.group, obj)
            self.assertEqual(sorted(perms), sorted(check.get_perms(obj)))

    def test_prefetch_user_perms(self):
        settings.DEBUG = True
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            group1 = Group.objects.create(name="group1")
            group2 = Group.objects.create(name="group2")
            user = User.objects.create(username="active_user", is_active=True)
            assign_perm("change_group", user, self.group)
            assign_perm("change_group", user, group1)
            checker = ObjectPermissionChecker(user)

            # Prefetch permissions
            prefetched_objects = [self.group, group1, group2]
            self.assertTrue(checker.prefetch_perms(prefetched_objects))
            query_count = len(connection.queries)

            # Checking cache is filled
            self.assertEqual(len(checker._obj_perms_cache), len(prefetched_objects))

            # Checking shouldn't spawn any queries
            checker.has_perm("change_group", self.group)
            self.assertEqual(len(connection.queries), query_count)

            # Checking for other permission but for Group object again
            # shouldn't spawn any query too
            checker.has_perm("delete_group", self.group)
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any queries
            checker.has_perm("change_group", group1)
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any queries
            # Even though User doesn't have perms on Group2, we still should
            #  not hit DB
            self.assertFalse(checker.has_perm("change_group", group2))
            self.assertEqual(len(connection.queries), query_count)
        finally:
            settings.DEBUG = False

    def test_prefetch_superuser_perms(self):
        settings.DEBUG = True
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            group1 = Group.objects.create(name="group1")
            user = User.objects.create(username="active_superuser", is_superuser=True, is_active=True)
            assign_perm("change_group", user, self.group)
            checker = ObjectPermissionChecker(user)

            # Prefetch permissions
            prefetched_objects = [self.group, group1]
            self.assertTrue(checker.prefetch_perms(prefetched_objects))
            query_count = len(connection.queries)

            # Checking cache is filled
            self.assertEqual(len(checker._obj_perms_cache), len(prefetched_objects))

            # Checking shouldn't spawn any queries
            checker.has_perm("change_group", self.group)
            self.assertEqual(len(connection.queries), query_count)

            # Checking for other permission but for Group object again
            # shouldn't spawn any query too
            checker.has_perm("delete_group", self.group)
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any queries
            checker.has_perm("change_group", group1)
            self.assertEqual(len(connection.queries), query_count)
        finally:
            settings.DEBUG = False

    def test_prefetch_group_perms(self):
        settings.DEBUG = True
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            group1 = Group.objects.create(name="group1")
            group2 = Group.objects.create(name="group2")
            assign_perm("change_group", group1, self.group)
            assign_perm("change_group", group1, group1)
            checker = ObjectPermissionChecker(group1)

            # Prefetch permissions
            prefetched_objects = [self.group, group1, group2]
            self.assertTrue(checker.prefetch_perms(prefetched_objects))

            query_count = len(connection.queries)

            # Checking cache is filled
            self.assertEqual(len(checker._obj_perms_cache), len(prefetched_objects))

            # Checking shouldn't spawn any queries
            checker.has_perm("change_group", self.group)
            self.assertEqual(len(connection.queries), query_count)

            # Checking for other permission but for Group object again
            # shouldn't spawn any query too
            checker.has_perm("delete_group", self.group)
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any queries
            checker.has_perm("change_group", group1)
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any queries
            # Even though User doesn't have perms on Group2, we still should
            #  not hit DB
            self.assertFalse(checker.has_perm("change_group", group2))
            self.assertEqual(len(connection.queries), query_count)
        finally:
            settings.DEBUG = False

    def test_prefetch_user_perms_direct_rel(self):
        settings.DEBUG = True
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            user = User.objects.create(username="active_user", is_active=True)
            projects = [Project.objects.create(name="Project%s" % i) for i in range(3)]
            assign_perm("change_project", user, projects[0])
            assign_perm("change_project", user, projects[1])

            checker = ObjectPermissionChecker(user)

            # Prefetch permissions
            self.assertTrue(checker.prefetch_perms(projects))
            query_count = len(connection.queries)

            # Checking cache is filled
            self.assertEqual(len(checker._obj_perms_cache), len(projects))

            # Checking shouldn't spawn any queries
            checker.has_perm("change_project", projects[0])
            self.assertEqual(len(connection.queries), query_count)

            # Checking for other permission but for Group object again
            # shouldn't spawn any query too
            checker.has_perm("delete_project", projects[0])
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any
            #  queries
            checker.has_perm("change_project", projects[1])
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any queries
            # Even though User doesn't have perms on projects[2], we still
            #  should not hit DB
            self.assertFalse(checker.has_perm("change_project", projects[2]))
            self.assertEqual(len(connection.queries), query_count)
        finally:
            settings.DEBUG = False

    def test_prefetch_superuser_perms_direct_rel(self):
        settings.DEBUG = True
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            user = User.objects.create(username="active_user", is_active=True, is_superuser=True)
            projects = [Project.objects.create(name="Project%s" % i) for i in range(2)]
            assign_perm("change_project", user, projects[0])

            checker = ObjectPermissionChecker(user)

            # Prefetch permissions
            self.assertTrue(checker.prefetch_perms(projects))
            query_count = len(connection.queries)

            # Checking cache is filled
            self.assertEqual(len(checker._obj_perms_cache), len(projects))

            # Checking shouldn't spawn any queries
            checker.has_perm("change_project", projects[0])
            self.assertEqual(len(connection.queries), query_count)

            # Checking for other permission but for Group object again
            # shouldn't spawn any query too
            checker.has_perm("delete_project", projects[0])
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any
            #  queries
            checker.has_perm("change_project", projects[1])
            self.assertEqual(len(connection.queries), query_count)
        finally:
            settings.DEBUG = False

    def test_prefetch_group_perms_direct_rel(self):
        settings.DEBUG = True
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            group = Group.objects.create(name="new-group")
            projects = [Project.objects.create(name="Project%s" % i) for i in range(3)]
            assign_perm("change_project", group, projects[0])
            assign_perm("change_project", group, projects[1])

            checker = ObjectPermissionChecker(group)

            # Prefetch permissions
            self.assertTrue(checker.prefetch_perms(projects))
            query_count = len(connection.queries)

            # Checking cache is filled
            self.assertEqual(len(checker._obj_perms_cache), len(projects))

            # Checking shouldn't spawn any queries
            checker.has_perm("change_project", projects[0])
            self.assertEqual(len(connection.queries), query_count)

            # Checking for other permission but for Group object again
            # shouldn't spawn any query too
            checker.has_perm("delete_project", projects[0])
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any
            #  queries
            checker.has_perm("change_project", projects[1])
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any queries
            # Even though User doesn't have perms on projects[2], we still
            #  should not hit DB
            self.assertFalse(checker.has_perm("change_project", projects[2]))
            self.assertEqual(len(connection.queries), query_count)
        finally:
            settings.DEBUG = False

    def test_autoprefetch_user_perms(self):
        settings.DEBUG = True
        guardian_settings.AUTO_PREFETCH = True
        ProjectUserObjectPermission.enabled = False
        ProjectGroupObjectPermission.enabled = False
        MixedGroupObjectPermission.enabled = False
        ReverseMixedUserObjectPermission.enabled = False
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            group1 = Group.objects.create(name="group1")
            group2 = Group.objects.create(name="group2")
            user = User.objects.create(username="active_user", is_active=True)
            assign_groups = [self.group, group1]
            for group in assign_groups:
                assign_perm("change_group", user, group)

            # Faux monkeypatching
            setattr(User, "evict_obj_perms_cache", evict_obj_perms_cache)

            # Try to evict non-existent cache, should return false
            self.assertFalse(user.evict_obj_perms_cache())

            checker = ObjectPermissionChecker(user)

            pre_query_count = len(connection.queries)
            # Fill cache
            checker._prefetch_cache()
            query_count = len(connection.queries)

            # Ensure two queries have been made
            self.assertEqual(query_count - pre_query_count, 2)

            # Check user has cache attribute
            self.assertTrue(hasattr(user, "_guardian_perms_cache"))

            # Checking cache is filled
            self.assertEqual(len(checker._obj_perms_cache), len(assign_groups))

            # Checking shouldn't spawn any queries
            self.assertTrue(checker.has_perm("change_group", self.group))
            self.assertTrue(user.has_perm("change_group", self.group))
            self.assertEqual(len(connection.queries), query_count)

            # Checking for other permission but for Group object again
            # shouldn't spawn any query too
            self.assertFalse(checker.has_perm("delete_group", self.group))
            self.assertFalse(user.has_perm("delete_group", self.group))
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any queries
            self.assertTrue(checker.has_perm("change_group", group1))
            self.assertTrue(user.has_perm("change_group", group1))
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any queries
            # Even though User doesn't have perms on Group2, we still should
            #  not hit DB
            self.assertFalse(checker.has_perm("change_group", group2))
            self.assertFalse(user.has_perm("change_group", group2))
            self.assertEqual(len(connection.queries), query_count)

            # Evict cache and verify that reloaded perms have changed
            self.assertTrue(user.evict_obj_perms_cache())
            self.assertFalse(hasattr(user, "_guardian_perms_cache"))
            assign_perm("delete_group", user, self.group)
            query_count = len(connection.queries)
            # New checker object so that we reload perms from db
            checker = ObjectPermissionChecker(user)
            self.assertTrue(checker.has_perm("delete_group", self.group))
            self.assertTrue(user.has_perm("delete_group", self.group))
            # Two more queries should have been executed
            self.assertEqual(len(connection.queries), query_count + 2)

        finally:
            settings.DEBUG = False
            guardian_settings.AUTO_PREFETCH = False
            ProjectUserObjectPermission.enabled = True
            ProjectGroupObjectPermission.enabled = True
            MixedGroupObjectPermission.enabled = True
            ReverseMixedUserObjectPermission.enabled = True

    def test_autoprefetch_superuser_perms(self):
        settings.DEBUG = True
        guardian_settings.AUTO_PREFETCH = True
        ProjectUserObjectPermission.enabled = False
        ProjectGroupObjectPermission.enabled = False
        MixedGroupObjectPermission.enabled = False
        ReverseMixedUserObjectPermission.enabled = False
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            group1 = Group.objects.create(name="group1")
            user = User.objects.create(username="active_superuser", is_superuser=True, is_active=True)
            assign_perm("change_group", user, self.group)
            checker = ObjectPermissionChecker(user)

            # Fill cache
            checker._prefetch_cache()
            query_count = len(connection.queries)

            # Check user has cache attribute
            self.assertTrue(hasattr(user, "_guardian_perms_cache"))

            # Checking shouldn't spawn any queries
            self.assertTrue(checker.has_perm("change_group", self.group))
            self.assertTrue(user.has_perm("change_group", self.group))
            self.assertEqual(len(connection.queries), query_count)

            # Checking for other permission but for Group object again
            # shouldn't spawn any query too
            self.assertTrue(checker.has_perm("delete_group", self.group))
            self.assertTrue(user.has_perm("delete_group", self.group))
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any queries
            self.assertTrue(checker.has_perm("change_group", group1))
            self.assertTrue(user.has_perm("change_group", group1))
            self.assertEqual(len(connection.queries), query_count)
        finally:
            settings.DEBUG = False
            guardian_settings.AUTO_PREFETCH = False
            ProjectUserObjectPermission.enabled = True
            ProjectGroupObjectPermission.enabled = True
            MixedGroupObjectPermission.enabled = True
            ReverseMixedUserObjectPermission.enabled = True

    def test_autoprefetch_superuser_get_perms(self):
        """With AUTO_PREFETCH on, get_perms() must still return every permission
        for an active superuser, just like it does with AUTO_PREFETCH off.

        Regression test for #1049: the AUTO_PREFETCH early return used to run
        before the superuser branch, so get_perms() returned [] (or only the
        explicitly assigned permissions) while has_perm() returned True.
        """
        guardian_settings.AUTO_PREFETCH = True
        try:
            user = User.objects.create(username="active_superuser", is_superuser=True, is_active=True)
            other_group = Group.objects.create(name="other-group")
            # An explicitly assigned object permission must not narrow the result.
            assign_perm("change_group", user, other_group)
            ctype = ContentType.objects.get_for_model(Group)
            expected = sorted(Permission.objects.filter(content_type=ctype).values_list("codename", flat=True))
            self.assertTrue(expected)

            checker = ObjectPermissionChecker(user)
            self.assertEqual(sorted(checker.get_perms(self.group)), expected)
            self.assertEqual(sorted(checker.get_perms(other_group)), expected)

            # The result is cached on the checker, so asking again is free.
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(sorted(checker.get_perms(self.group)), expected)
            self.assertEqual(len(queries), 0)
        finally:
            guardian_settings.AUTO_PREFETCH = False

    def test_autoprefetch_superuser_get_obj_perms_tag(self):
        """The get_obj_perms template tag must list every permission for an
        active superuser when AUTO_PREFETCH is on (#1049)."""
        guardian_settings.AUTO_PREFETCH = True
        try:
            user = User.objects.create(username="active_superuser", is_superuser=True, is_active=True)
            ctype = ContentType.objects.get_for_model(Group)
            expected = set(Permission.objects.filter(content_type=ctype).values_list("codename", flat=True))
            self.assertTrue(expected)

            template = Template(
                '{% load guardian_tags %}{% get_obj_perms user for group as "obj_perms" %}{{ obj_perms|join:"," }}'
            )
            output = template.render(Context({"user": user, "group": self.group}))
            self.assertEqual(set(output.split(",")), expected)
        finally:
            guardian_settings.AUTO_PREFETCH = False

    def test_autoprefetch_group_perms(self):
        settings.DEBUG = True
        guardian_settings.AUTO_PREFETCH = True
        ProjectUserObjectPermission.enabled = False
        ProjectGroupObjectPermission.enabled = False
        MixedGroupObjectPermission.enabled = False
        ReverseMixedUserObjectPermission.enabled = False
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            group = Group.objects.create(name="new-group")
            projects = [Project.objects.create(name="Project%s" % i) for i in range(3)]
            assign_perm("change_project", group, projects[0])
            assign_perm("change_project", group, projects[1])

            checker = ObjectPermissionChecker(group)

            pre_query_count = len(connection.queries)
            # Fill cache
            checker._prefetch_cache()
            query_count = len(connection.queries)

            # Ensure only one query has been made
            self.assertEqual(query_count - pre_query_count, 1)

            # Check group has cache attribute
            self.assertTrue(hasattr(group, "_guardian_perms_cache"))

            # Checking shouldn't spawn any queries
            self.assertTrue(checker.has_perm("change_project", projects[0]))
            self.assertEqual(len(connection.queries), query_count)

            # Checking for other permission but for Group object again
            # shouldn't spawn any query too
            self.assertFalse(checker.has_perm("delete_project", projects[0]))
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any
            #  queries
            self.assertTrue(checker.has_perm("change_project", projects[1]))
            self.assertEqual(len(connection.queries), query_count)

            # Checking for same model but other instance shouldn't spawn any queries
            # Even though User doesn't have perms on projects[2], we still
            #  should not hit DB
            self.assertFalse(checker.has_perm("change_project", projects[2]))
            self.assertEqual(len(connection.queries), query_count)
        finally:
            settings.DEBUG = False
            guardian_settings.AUTO_PREFETCH = False
            ProjectUserObjectPermission.enabled = True
            ProjectGroupObjectPermission.enabled = True
            MixedGroupObjectPermission.enabled = True
            ReverseMixedUserObjectPermission.enabled = True

    def test_autoprefetch_direct_rel_perms(self):
        """AUTO_PREFETCH must also pick up permissions stored in a direct
        (non-generic) permission model, not just the generic/shared one.

        Regression test: `_prefetch_cache()` used to resolve
        `get_user_obj_perms_model()` / `get_group_obj_perms_model()` with no
        object, which always returns the generic model. Permissions assigned
        through a project-specific model like `ProjectUserObjectPermission`
        were therefore silently invisible to prefetching, and `has_perm`
        returned `False` even though the permission existed in the database.
        """
        settings.DEBUG = True
        guardian_settings.AUTO_PREFETCH = True
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            project = Project.objects.create(name="direct-rel-project")
            other_project = Project.objects.create(name="unassigned-project")

            # One permission via the generic path (a Group has no direct
            # model), one via the direct path (Project does) - same user.
            assign_perm("change_group", self.user, self.group)
            assign_perm("change_project", self.user, project)

            checker = ObjectPermissionChecker(self.user)
            checker._prefetch_cache()
            query_count = len(connection.queries)

            # Both the generic-path and the direct-path permissions resolve...
            self.assertTrue(checker.has_perm("change_group", self.group))
            self.assertTrue(checker.has_perm("change_project", project))
            # ...and checking again doesn't spawn any further queries.
            self.assertEqual(len(connection.queries), query_count)

            # A permission that was never assigned is still correctly denied,
            # rather than raising or falling back to a database hit.
            self.assertFalse(checker.has_perm("change_project", other_project))
            self.assertEqual(len(connection.queries), query_count)

            # Same coverage on the group side.
            group_project = Project.objects.create(name="group-direct-rel-project")
            assign_perm("change_project", self.group, group_project)
            group_checker = ObjectPermissionChecker(self.group)
            group_checker._prefetch_cache()
            self.assertTrue(group_checker.has_perm("change_project", group_project))
        finally:
            settings.DEBUG = False
            guardian_settings.AUTO_PREFETCH = False

    def test_autoprefetch_direct_rel_perms_inherited_from_group(self):
        """A user must inherit permissions that their group holds in a direct
        (non-generic) permission model when AUTO_PREFETCH is on."""
        settings.DEBUG = True
        guardian_settings.AUTO_PREFETCH = True
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            project = Project.objects.create(name="inherited-project")
            other_project = Project.objects.create(name="not-inherited-project")

            member = User.objects.create(username="group_member", is_active=True)
            member.groups.add(self.group)
            assign_perm("change_project", self.group, project)

            checker = ObjectPermissionChecker(member)
            checker._prefetch_cache()
            query_count = len(connection.queries)

            self.assertTrue(checker.has_perm("change_project", project))
            self.assertFalse(checker.has_perm("change_project", other_project))
            self.assertEqual(len(connection.queries), query_count)
        finally:
            settings.DEBUG = False
            guardian_settings.AUTO_PREFETCH = False

    def test_direct_obj_perms_models_skips_proxy_models(self):
        """Proxy models of a direct permission model share its table and must not
        be returned as separate direct models (they'd be queried twice)."""
        from django.apps import apps

        from guardian.models import UserObjectPermissionBase
        from guardian.utils import get_direct_obj_perms_models, get_user_obj_perms_model

        class ProxyProjectUserObjectPermission(ProjectUserObjectPermission):
            class Meta:
                proxy = True
                app_label = "testapp"

        try:
            models = get_direct_obj_perms_models(UserObjectPermissionBase, get_user_obj_perms_model())
            self.assertIn(ProjectUserObjectPermission, models)
            self.assertNotIn(ProxyProjectUserObjectPermission, models)
        finally:
            apps.all_models["testapp"].pop("proxyprojectuserobjectpermission", None)
            apps.clear_cache()

    def test_prefetch_user_perms_with_empty_objects(self):
        settings.DEBUG = True
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            group1 = Group.objects.create(name="group1")
            user = User.objects.create(username="active_user", is_active=True)
            assign_perm("change_group", user, self.group)
            assign_perm("change_group", user, group1)
            checker = ObjectPermissionChecker(user)

            # Checking that prefetching with empty objects does not raise an error
            # This is a regression test for issue #519
            prefetched_objects = []
            self.assertTrue(checker.prefetch_perms(prefetched_objects))
            query_count = len(connection.queries)

            # Checking cache is empty
            self.assertEqual(len(checker._obj_perms_cache), 0)

            # Checking should work but will spawn queries as nothing was prefetched
            checker.has_perm("change_group", self.group)
            self.assertGreater(len(connection.queries), query_count)
        finally:
            settings.DEBUG = False

    def test_prefetch_performance(self):
        checker = ObjectPermissionChecker(self.user)
        with CaptureQueriesContext(connection) as queries:
            checker.prefetch_perms(Group.objects.all())

        auth_group_from = "FROM %s" % connection.ops.quote_name("auth_group")
        # Ignore other queries that JOIN this table.
        group_selects = [q for q in queries if q["sql"].endswith(auth_group_from)]
        self.assertEqual(len(group_selects), 1)

    def test_prefetch_multiple_model_types_user_perms(self):
        settings.DEBUG = True
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            group1 = Group.objects.create(name="group_multi_1")
            group2 = Group.objects.create(name="group_multi_2")
            project1 = Project.objects.create(name="ProjectMulti1")
            project2 = Project.objects.create(name="ProjectMulti2")
            user = User.objects.create(username="multi_model_user", is_active=True)

            assign_perm("change_group", user, group1)
            assign_perm("change_project", user, project1)
            checker = ObjectPermissionChecker(user)

            mixed_objects = [group1, project1, group2, project2]
            self.assertTrue(checker.prefetch_perms(mixed_objects))
            query_count = len(connection.queries)

            self.assertEqual(len(checker._obj_perms_cache), len(mixed_objects))
            self.assertTrue(checker.has_perm("change_group", group1))
            self.assertFalse(checker.has_perm("change_group", group2))
            self.assertTrue(checker.has_perm("change_project", project1))
            self.assertFalse(checker.has_perm("change_project", project2))
            self.assertEqual(len(connection.queries), query_count)
        finally:
            settings.DEBUG = False

    def test_prefetch_multiple_model_types_superuser_and_group_perms(self):
        settings.DEBUG = True
        try:
            from django.db import connection

            ContentType.objects.clear_cache()
            group1 = Group.objects.create(name="group_multi_target")
            owner_group = Group.objects.create(name="group_multi_owner")
            project1 = Project.objects.create(name="ProjectMultiSuper")
            superuser = User.objects.create(username="multi_superuser", is_superuser=True, is_active=True)

            su_checker = ObjectPermissionChecker(superuser)
            self.assertTrue(su_checker.prefetch_perms([group1, project1]))
            su_queries = len(connection.queries)
            self.assertTrue(su_checker.has_perm("change_group", group1))
            self.assertTrue(su_checker.has_perm("change_project", project1))
            self.assertEqual(len(connection.queries), su_queries)

            assign_perm("change_group", owner_group, group1)
            assign_perm("change_project", owner_group, project1)
            group_checker = ObjectPermissionChecker(owner_group)
            self.assertTrue(group_checker.prefetch_perms([group1, project1]))
            grp_queries = len(connection.queries)
            self.assertTrue(group_checker.has_perm("change_group", group1))
            self.assertTrue(group_checker.has_perm("change_project", project1))
            self.assertEqual(len(connection.queries), grp_queries)
        finally:
            settings.DEBUG = False
