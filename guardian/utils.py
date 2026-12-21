"""
django-guardian helper functions.

Functions defined within this module are a part of django-guardian's internal functionality
and be considered unstable; their APIs may change in any future releases.
"""

from collections import defaultdict
from functools import lru_cache
import gc
from itertools import chain
import logging
from math import ceil
import os
import time
from typing import Any

from django.apps import apps as django_apps
from django.conf import settings
from django.contrib.auth import REDIRECT_FIELD_NAME, get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db.models import Model, QuerySet
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseForbidden,
    HttpResponseNotFound,
    HttpResponseRedirect,
)
from django.shortcuts import render

from guardian.conf import settings as guardian_settings
from guardian.ctypes import get_content_type
from guardian.exceptions import NotUserNorGroup

logger = logging.getLogger(__name__)


def abspath(*args):
    """Join path arguments and return their absolute path"""
    return os.path.abspath(os.path.join(*args))


def _get_anonymous_user_cached() -> Any:
    """Internal cached version of get_anonymous_user using Django's cache system."""
    cache_key = f"guardian:anonymous_user:{guardian_settings.ANONYMOUS_USER_NAME}"

    # Try to get from cache first
    user = cache.get(cache_key)
    if user is not None:
        return user

    # If not in cache, get from database and cache it
    user_model = get_user_model()
    lookup = {user_model.USERNAME_FIELD: guardian_settings.ANONYMOUS_USER_NAME}  # type: ignore[attr-defined]
    user = user_model.objects.get(**lookup)

    # Cache with TTL from settings
    # -1 means cache indefinitely (None), positive number is TTL in seconds
    ttl = None if guardian_settings.ANONYMOUS_USER_CACHE_TTL == -1 else guardian_settings.ANONYMOUS_USER_CACHE_TTL
    cache.set(cache_key, user, ttl)
    return user


def _get_anonymous_user_uncached() -> Any:
    """Internal uncached version of get_anonymous_user."""
    user_model = get_user_model()
    lookup = {user_model.USERNAME_FIELD: guardian_settings.ANONYMOUS_USER_NAME}  # type: ignore[attr-defined]
    return user_model.objects.get(**lookup)


def get_anonymous_user() -> Any:
    """Get the django-guardian equivalent of the anonymous user.

    It returns a `User` model instance (not `AnonymousUser`) depending on
    `ANONYMOUS_USER_NAME` configuration.

    This function can be cached to avoid repetitive database queries based on the
    `GUARDIAN_ANONYMOUS_USER_CACHE_TTL` setting:
    - 0 (default): No caching, each call performs a fresh database query
    - Positive number: Cache for that many seconds
    - -1: Cache indefinitely (not recommended)

    See Also:
        See the configuration docs that explain that the Guardian anonymous user is
        not equivalent to Django's AnonymousUser.

        - [Guardian Configuration](https://django-guardian.readthedocs.io/en/stable/configuration.html)
        - [ANONYMOUS_USER_NAME configuration](https://django-guardian.readthedocs.io/en/stable/configuration.html#anonymous-user-nam)
        - [ANONYMOUS_USER_CACHE_TTL configuration](https://django-guardian.readthedocs.io/en/stable/configuration.html#anonymous-user-cache-ttl)
    """
    if guardian_settings.ANONYMOUS_USER_CACHE_TTL > 0 or guardian_settings.ANONYMOUS_USER_CACHE_TTL == -1:
        return _get_anonymous_user_cached()
    else:
        return _get_anonymous_user_uncached()


@lru_cache(None)
def _warn_missing_anonymous_user(username: str) -> None:
    """Log the missing anonymous user once per process to avoid flooding logs."""
    logger.warning(
        "Anonymous user %r does not exist; denying object permissions for anonymous users. "
        "Run `manage.py migrate` to recreate it, or set ANONYMOUS_USER_NAME = None "
        "to disable anonymous user support.",
        username,
    )


def get_anonymous_user_or_none() -> Any | None:
    """Get the django-guardian anonymous user, or `None` if it is unavailable.

    Returns `None` when anonymous support is disabled (`ANONYMOUS_USER_NAME = None`)
    or when the anonymous user row does not exist (e.g. after a database restore),
    so callers can deny access instead of raising `DoesNotExist`. Denying is
    accurate: object permissions are deleted along with the anonymous user row.
    A warning is logged once per process when the row is missing.
    """
    if guardian_settings.ANONYMOUS_USER_NAME is None:
        return None
    try:
        return get_anonymous_user()
    except get_user_model().DoesNotExist:
        _warn_missing_anonymous_user(guardian_settings.ANONYMOUS_USER_NAME)
        return None


def get_identity(identity: Model) -> tuple[Any | None, Any | None]:
    """Get a tuple with the identity of the given input.

    Returns a tuple with one of the members set to `None` depending on whether the input is
    a `Group` instance or a `User` instance.
    Also accepts AnonymousUser instance but would return `User` instead.
    It is convenient and needed for authorization backend to support anonymous users.

    Returns:
         Either (user_obj, None) or (None, group_obj) depending on the input type.

    Parameters:
        identity (User | Group): Instance of `User` or `Group` to get identity from.

    Raises:
        NotUserNorGroup: If the function cannot return proper identity instance

    Examples:
        ```shell
        >>> from django.contrib.auth.models import User, Group
        >>> user = User.objects.create(username='joe')
        >>> get_identity(user)
        (<User: joe>, None)

        >>> group = Group.objects.create(name='users')
        >>> get_identity(group)
        (None, <Group: users>)

        >>> anon = AnonymousUser()
        >>> get_identity(anon)
        (<User: AnonymousUser>, None)

        >>> get_identity("not instance")
        ...
        NotUserNorGroup: User/AnonymousUser or Group instance is required (got )
        ```
    """
    if isinstance(identity, AnonymousUser):
        identity = get_anonymous_user()

    group_model = get_group_obj_perms_model().group.field.related_model  # type: ignore[attr-defined]

    # get identity from queryset model type
    if isinstance(identity, QuerySet):
        identity_model_type = identity.model
        if issubclass(identity_model_type, get_user_model()):
            return identity, None
        elif issubclass(identity_model_type, group_model):
            return None, identity

    # get identity from the first element in the list
    if isinstance(identity, list):
        if not identity:
            return None, None
        if isinstance(identity[0], get_user_model()):
            return identity, None
        if isinstance(identity[0], group_model):
            return None, identity

    if isinstance(identity, get_user_model()):
        return identity, None
    if isinstance(identity, group_model):
        return None, identity

    raise NotUserNorGroup("User/AnonymousUser or Group instance is required (got %s)" % identity)


def get_40x_or_None(
    request: HttpRequest,
    perms: list[str],
    obj: Any | None = None,
    login_url: Any | None = None,
    redirect_field_name: str | None = None,
    return_403: bool = False,
    return_404: bool = False,
    permission_denied_message: str = "",
    accept_global_perms: bool = False,
    any_perm: bool = False,
) -> HttpResponseForbidden | HttpResponseNotFound | HttpResponseRedirect | HttpResponse | None:
    login_url = login_url or settings.LOGIN_URL
    redirect_field_name = redirect_field_name or REDIRECT_FIELD_NAME

    # Handles both original and with object provided permission check
    # as `obj` defaults to None

    has_permissions = False
    # global perms check first (if accept_global_perms)
    if accept_global_perms:
        if any_perm:
            has_permissions = any(request.user.has_perm(perm) for perm in perms)  # type: ignore[union-attr]
        else:
            has_permissions = all(request.user.has_perm(perm) for perm in perms)  # type: ignore[union-attr]
    # if still no permission granted, try obj perms
    if not has_permissions:
        if any_perm:
            has_permissions = any(request.user.has_perm(perm, obj) for perm in perms)  # type: ignore[union-attr]
        else:
            has_permissions = all(request.user.has_perm(perm, obj) for perm in perms)  # type: ignore[union-attr]

    if not has_permissions:
        if return_403:
            if guardian_settings.RENDER_403:
                response = render(
                    request,
                    guardian_settings.TEMPLATE_403,
                    context={"exception": permission_denied_message},
                )
                response.status_code = 403
                return response
            elif guardian_settings.RAISE_403:
                raise PermissionDenied(permission_denied_message)
            return HttpResponseForbidden()
        if return_404:
            if guardian_settings.RENDER_404:
                response = render(request, guardian_settings.TEMPLATE_404)
                response.status_code = 404
                return response
            elif guardian_settings.RAISE_404:
                raise Http404
            return HttpResponseNotFound()
        else:
            from django.contrib.auth.views import redirect_to_login

            return redirect_to_login(request.get_full_path(), login_url, redirect_field_name)
    return None


def get_obj_perm_model_by_conf(setting_name: str) -> type[Model]:
    """Return the model that matches the guardian settings.

    Parameters:
        setting_name (str): The name of the setting to get the model from.

    Returns:
        The model class that matches the guardian settings.

    Raises:
        ImproperlyConfigured: If the setting value is not an installed model or
            does not follow the format 'app_label.model_name'.
    """
    setting_value: str = getattr(guardian_settings, setting_name)
    try:
        return django_apps.get_model(setting_value, require_ready=False)  # type: ignore
    except ValueError as e:
        raise ImproperlyConfigured(f"{setting_value} must be of the form 'app_label.model_name'") from e
    except LookupError as e:
        raise ImproperlyConfigured(
            f"{setting_name} refers to model '{setting_value}' that has not been installed"
        ) from e


# How many object pks one existence query of _orphans looks up, well below
# SQLite's limit on bound parameters.
_ORPHAN_LOOKUP_CHUNK = 500


def _orphans(perms: list) -> set[int]:
    """The ``id()`` of each object permission in ``perms`` whose object is gone.

    The same check as ``perm.content_object is None``, but with one query per
    content type (per ``_ORPHAN_LOOKUP_CHUNK`` objects) for the objects that
    exist instead of one per permission; only a permission whose object was
    not found is checked on its own, as before. Permissions with a direct
    foreign key, and those of a content type whose model no longer exists, are
    checked one by one, as before.
    """
    from guardian.models.models import BaseGenericObjectPermission

    orphans: set[int] = set()
    # Grouped by database too: the generic foreign key looks in the
    # permission's own database.
    by_type: dict[tuple[str | None, int], list] = defaultdict(list)
    for perm in perms:
        if isinstance(perm, BaseGenericObjectPermission):
            by_type[(perm._state.db, perm.content_type_id)].append(perm)
        elif perm.content_object is None:
            orphans.add(id(perm))
    for (using, content_type_id), typed in by_type.items():
        model = ContentType.objects.db_manager(using).get_for_id(content_type_id).model_class()
        if model is None:
            # Nothing to query in bulk. A missing model does not prove the
            # objects are gone (an app left out of INSTALLED_APPS, a renamed
            # model), so each permission is checked as before.
            orphans.update(id(perm) for perm in typed if perm.content_object is None)
            continue
        pk_field = model._meta.pk
        objects = model._base_manager.using(using)
        for start in range(0, len(typed), _ORPHAN_LOOKUP_CHUNK):
            chunk = typed[start : start + _ORPHAN_LOOKUP_CHUNK]
            existing = set(objects.filter(pk__in=[perm.object_pk for perm in chunk]).values_list("pk", flat=True))
            for perm in chunk:
                # A miss is confirmed the old way: the database may match a pk
                # that Python does not (a case-insensitive collation), and
                # deletion must stay as conservative as before.
                if pk_field.to_python(perm.object_pk) not in existing and perm.content_object is None:
                    orphans.add(id(perm))
    return orphans


def clean_orphan_obj_perms(
    batch_size: int | None = None,
    max_batches: int | None = None,
    max_duration_secs: int | None = None,
    skip_batches: int = 0,
) -> int:
    """
    Removes orphan object permissions using queryset slice-based batching,
    batch skipping, batch limit, and time-based interruption.
    """

    UserObjectPermission = get_user_obj_perms_model()
    GroupObjectPermission = get_group_obj_perms_model()

    deleted = 0
    scanned = 0
    processed_batches = 0
    batch_count = 0
    start_time = time.monotonic()

    if batch_size is None:
        all_objs = list(
            chain(
                UserObjectPermission.objects.order_by("pk"),
                GroupObjectPermission.objects.order_by("pk"),
            )
        )

        orphans: set[int] = set()
        for index, obj in enumerate(all_objs):
            if max_duration_secs is not None and (time.monotonic() - start_time >= max_duration_secs):
                logger.info(f"Time limit of {max_duration_secs}s reached.")
                break

            if index % _ORPHAN_LOOKUP_CHUNK == 0:
                orphans = _orphans(all_objs[index : index + _ORPHAN_LOOKUP_CHUNK])
            scanned += 1
            if id(obj) in orphans:
                logger.debug("Removing %s (pk=%d)", obj, obj.pk)
                obj.delete()
                deleted += 1
        processed_batches = 1
    else:
        total_user = UserObjectPermission.objects.count()
        total_group = GroupObjectPermission.objects.count()

        # User and group permissions are batched separately, so a partial last
        # user batch is followed by full group batches. Count them per table.
        total_batches_possible = ceil(total_user / batch_size) + ceil(total_group / batch_size)

        remaining_batches = total_batches_possible - skip_batches
        if max_batches is not None:
            remaining_batches = min(remaining_batches, max_batches)

        logger.info(
            f"Starting orphan object permissions cleanup with batch_size={batch_size}, "
            f"max_batches={max_batches}, max_duration_secs={max_duration_secs}, skip_batches={skip_batches}"
        )

        # Process User permissions first
        user_processed = 0
        user_deleted = 0
        user_last_pk = None
        user_total = UserObjectPermission.objects.count()

        # Skip user batches if needed
        user_skip_records = min(skip_batches * batch_size, user_total)
        user_remaining = user_total - user_skip_records

        while user_remaining > 0 and remaining_batches > 0:
            if max_duration_secs is not None and (time.monotonic() - start_time >= max_duration_secs):
                logger.info(f"Time limit of {max_duration_secs}s reached.")
                break

            gc.collect()

            current_batch_size = min(batch_size, user_remaining)
            # Only the first batch uses an offset. Deleting orphans shifts the
            # remaining rows down, so later batches continue after the last
            # seen pk instead of at a growing offset that would skip rows.
            user_qs = UserObjectPermission.objects.order_by("pk")
            if user_last_pk is None:
                user_batch = list(user_qs[user_skip_records : user_skip_records + current_batch_size])
            else:
                user_batch = list(user_qs.filter(pk__gt=user_last_pk)[:current_batch_size])

            if not user_batch:
                break

            user_last_pk = user_batch[-1].pk
            scanned += len(user_batch)
            user_processed += len(user_batch)
            user_remaining -= len(user_batch)

            orphans = _orphans(user_batch)
            orphan_pks = [obj.pk for obj in user_batch if id(obj) in orphans]

            if orphan_pks:
                logger.info(
                    f"!!! Found {len(orphan_pks)} orphan user permissions in batch {processed_batches + 1}. !!!"
                )
                UserObjectPermission.objects.filter(pk__in=orphan_pks).delete()
                deleted += len(orphan_pks)
                user_deleted += len(orphan_pks)

            processed_batches += 1
            batch_count += 1
            remaining_batches -= 1

            logger.info(f"Processed user batch {processed_batches}, scanned {scanned} objects.")

        # Process Group permissions
        group_processed = 0
        group_deleted = 0
        group_skip_records = 0
        if remaining_batches > 0:
            group_last_pk = None
            group_total = GroupObjectPermission.objects.count()

            # Calculate skip for group permissions
            total_user_batches = ceil(user_total / batch_size) if user_total > 0 else 0
            group_skip_batches = max(0, skip_batches - total_user_batches)
            group_skip_records = min(group_skip_batches * batch_size, group_total)
            group_remaining = group_total - group_skip_records

            while group_remaining > 0 and remaining_batches > 0:
                if max_duration_secs is not None and (time.monotonic() - start_time >= max_duration_secs):
                    logger.info(f"Time limit of {max_duration_secs}s reached.")
                    break

                gc.collect()

                current_batch_size = min(batch_size, group_remaining)
                group_qs = GroupObjectPermission.objects.order_by("pk")
                if group_last_pk is None:
                    group_batch = list(group_qs[group_skip_records : group_skip_records + current_batch_size])
                else:
                    group_batch = list(group_qs.filter(pk__gt=group_last_pk)[:current_batch_size])

                if not group_batch:
                    break

                group_last_pk = group_batch[-1].pk
                scanned += len(group_batch)
                group_processed += len(group_batch)
                group_remaining -= len(group_batch)

                orphans = _orphans(group_batch)
                orphan_pks = [obj.pk for obj in group_batch if id(obj) in orphans]

                if orphan_pks:
                    logger.info(
                        f"!!! Found {len(orphan_pks)} orphan group permissions in batch {processed_batches + 1}. !!!"
                    )
                    GroupObjectPermission.objects.filter(pk__in=orphan_pks).delete()
                    deleted += len(orphan_pks)
                    group_deleted += len(orphan_pks)

                processed_batches += 1
                batch_count += 1
                remaining_batches -= 1

                logger.info(f"Processed group batch {processed_batches}, scanned {scanned} objects.")

        # skip_batches counts batches of rows that still exist, so base the
        # resume point on the rows kept rather than the rows scanned. Rounding
        # down may rescan a few rows on resume, but never skips any.
        if user_remaining > 0:
            resume_skip_batches = (user_skip_records + user_processed - user_deleted) // batch_size
        else:
            resume_skip_batches = (
                ceil((user_total - user_deleted) / batch_size)
                + (group_skip_records + group_processed - group_deleted) // batch_size
            )

    logger.info(
        f"Finished orphan object permissions cleanup. "
        f"Scanned: {scanned} | Removed: {deleted} | "
        f"Batches processed: {processed_batches}"
    )

    if batch_size:
        suggestion = (
            f"To resume cleanup, call:\n"
            f"clean_orphan_obj_perms(batch_size={batch_size}, "
            f"skip_batches={resume_skip_batches}, "
        )
        if max_batches is not None:
            suggestion += f"max_batches={max_batches - batch_count}, "
        if max_duration_secs is not None:
            suggestion += f"max_duration_secs={max_duration_secs}, "
        suggestion = suggestion.rstrip(", ") + ")"
        logger.info(suggestion)

    return deleted


# TODO: should raise error when multiple UserObjectPermission direct relations
# are defined


def get_obj_perms_model(obj: Model | None, base_cls: type[Model], generic_cls: type[Model]) -> type[Model]:
    """Return the matching object permission model for the obj class.

    Defaults to returning the generic object permission when no direct foreignkey is defined, or obj is None.
    """
    # Default to the generic object permission model
    # when None obj is provided
    if obj is None:
        return generic_cls

    if isinstance(obj, Model):
        obj = obj.__class__

    fields = (
        f
        for f in obj._meta.get_fields()  # type: ignore[union-attr] # obj is already checked for None
        if (f.one_to_many or f.one_to_one) and f.auto_created
    )

    for attr in fields:
        model = getattr(attr, "related_model", None)
        if model and issubclass(model, base_cls) and model is not generic_cls and getattr(model, "enabled", True):
            # if model is generic one it would be returned anyway
            if not model.objects.is_generic():
                # make sure that content_object's content_type is the same as
                # the one of given obj
                fk = model._meta.get_field("content_object")
                if get_content_type(obj) == get_content_type(fk.remote_field.model):
                    return model
    return generic_cls


def get_direct_obj_perms_models(base_cls: type[Model], generic_cls: type[Model]) -> list[type[Model]]:
    """Return every installed, enabled direct object permission model.

    A "direct" model is a subclass of `base_cls` that targets one specific
    model via a `content_object` foreign key, as opposed to `generic_cls`
    which stores permissions for any model via the contenttypes framework.
    Unlike `get_obj_perms_model`, this is not scoped to a single target
    model - it is used by prefetching, which has no single `obj` to resolve
    against and needs every direct model that might hold a match.
    """
    return [
        model
        for model in django_apps.get_models()
        if (
            issubclass(model, base_cls)
            and model is not generic_cls
            and not model._meta.abstract
            and not model._meta.proxy
            and getattr(model, "enabled", True)
            and not model.objects.is_generic()
            # Only the model that declares `content_object` itself owns the
            # relation; proxies and multi-table subclasses inherit it and would
            # query the same rows twice.
            and any(f.name == "content_object" for f in model._meta.local_fields)
        )
    ]


def get_user_obj_perms_model(obj: Model | None = None) -> type[Model]:
    """Returns model class that connects given `obj` and User class.

    If obj is not specified, then the user generic object permission model
    that is returned is determined by the guardian settings for 'USER_OBJ_PERMS_MODEL'.
    """
    from guardian.models import UserObjectPermissionBase

    UserObjectPermission = get_obj_perm_model_by_conf("USER_OBJ_PERMS_MODEL")
    return get_obj_perms_model(obj, UserObjectPermissionBase, UserObjectPermission)


def get_group_obj_perms_model(obj: Model | None = None) -> type[Model]:
    """Returns model class that connects given `obj` and Group class.

    If obj is not specified, then the group generic object permission model
    that is returned is determined by the guardian settings for 'GROUP_OBJ_PERMS_MODEL'.
    """
    from guardian.models import GroupObjectPermissionBase

    GroupObjectPermission = get_obj_perm_model_by_conf("GROUP_OBJ_PERMS_MODEL")
    return get_obj_perms_model(obj, GroupObjectPermissionBase, GroupObjectPermission)


def evict_obj_perms_cache(obj: Any) -> bool:
    if hasattr(obj, "_guardian_perms_cache"):
        delattr(obj, "_guardian_perms_cache")
        return True
    return False
