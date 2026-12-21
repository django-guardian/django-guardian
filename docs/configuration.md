---
title: Configuration
description: Configuration options and django settings for django-guardian.
---

# Configuration

After [installation](./installation.md), we can prepare our project for object permissions handling.
In a settings module we need to add guardian to `INSTALLED_APPS`:

```python
INSTALLED_APPS = (
    # ...
    'guardian',
)
```

and hook guardian's authentication backend:

```python
AUTHENTICATION_BACKENDS = (
    'django.contrib.auth.backends.ModelBackend',  # this is default
    'guardian.backends.ObjectPermissionBackend',
)
```

!!! note

    Once project is configured to work with `django-guardian`, calling
    `migrate` management command would create `User` instance for anonymous
    user support (with name of `AnonymousUser`).

!!! note

    The Guardian anonymous user is different from the Django Anonymous user.
    The Django Anonymous user does not have an entry in the database,
    however the Guardian anonymous user does. This means that the following
    code will return an unexpected result:

    ``` python
    from django.contrib.auth import get_user_model
    User = get_user_model()
    anon = User.get_anonymous()
    anon.is_anonymous  # returns False
    ```


We can change id to whatever we like. Project should be now ready to use
object permissions.

# Optional settings

Guardian has the following, optional configuration variables:

## `GUARDIAN_RAISE_403`

!!! abstract "Added in version 1.0.4"

If set to `True`, guardian would raise `django.core.exceptions.PermissionDenied` error instead of returning
empty `django.http.HttpResponseForbidden`.

!!! warning

    Remember that you cannot use both
    `GUARDIAN_RENDER_403` **AND** `GUARDIAN_RAISE_403` - if both are set
    to `True`, `django.core.exceptions.ImproperlyConfigured` would be raised.

## `GUARDIAN_RENDER_403`

!!! abstract "Added in version 1.0.4"

If set to `True`, guardian would try to render 403 response rather than
return content less `django.http.HttpResponseForbidden`.
Would use template pointed by `GUARDIAN_TEMPLATE_403` to do that. Default is `False`.

!!! warning

    Remember that you cannot use both
    `GUARDIAN_RENDER_403`{.interpreted-text role="setting"} **AND**
    `GUARDIAN_RAISE_403`{.interpreted-text role="setting"} - if both are set
    to `True`, `django.core.exceptions.ImproperlyConfigured` would be
    raised.

## `GUARDIAN_TEMPLATE_403`

!!! abstract "Added in version 1.0.4"

Tells parts of guardian what template to use for responses with status
code `403` (i.e. `api-decorators-permission_required`). Defaults to `403.html`.

## `GUARDIAN_RAISE_404`

If set to `True`, guardian would raise `django.http.Http404` instead of returning
empty `django.http.HttpResponseNotFound`. Default is `False`.

!!! warning

    Remember that you cannot use both
    `GUARDIAN_RENDER_404` **AND** `GUARDIAN_RAISE_404` - if both are set
    to `True`, `django.core.exceptions.ImproperlyConfigured` would be raised.

## `GUARDIAN_RENDER_404`

If set to `True`, guardian would try to render 404 response rather than
return content less `django.http.HttpResponseNotFound`.
Would use template pointed by `GUARDIAN_TEMPLATE_404` to do that. Default is `False`.

## `GUARDIAN_TEMPLATE_404`

Tells parts of guardian what template to use for responses with status
code `404` (i.e. `permission_required_or_404`). Defaults to `404.html`.


## `ANONYMOUS_USER_NAME`

!!! abstract "Added in version 1.4.2"

This is the username of the anonymous user. Used to create the anonymous
user and subsequently fetch the anonymous user as required.

If `ANONYMOUS_USER_NAME` is set to `None`, anonymous user object
permissions-are disabled. You may need to choose this option if creating
an `User` object-to represent anonymous users would be problematic in
your environment.

Defaults to `"AnonymousUser"`.

!!! note "Missing anonymous user"

    If the anonymous user row does not exist (for example, after a database
    restore), read checks for `AnonymousUser` deny access and log a warning
    once per process instead of raising `DoesNotExist`. Running
    `manage.py migrate` recreates the row. Assigning or removing permissions
    for `AnonymousUser` still raises.


!!! tip
    [Django's docs on substituting a custom user model](https://docs.djangoproject.com/en/stable/topics/auth/customizing/#substituting-a-custom-user-model)

## `GUARDIAN_GET_INIT_ANONYMOUS_USER`

!!! abstract "Added in version 1.2"

Guardian supports object level permissions for anonymous users, however,
when in our project we use a custom User model, default function might
fail. This can lead to issues as `guardian` tries to create anonymous
user after each `migrate` call. Object that is going to be created is
retrieved using function pointed by this setting. Once retrieved, `save`
method would be called on that instance.

Defaults to `"guardian.management.get_init_anonymous_user"`.

!!! tip "See also `custom-user-model-anonymous`"

## `GUARDIAN_GET_CONTENT_TYPE`

!!! info "Added in 1.5"

Guardian allows applications to supply a custom function to retrieve the
content type from objects and models. This is useful when a class or
class hierarchy uses the `ContentType` framework in an non-standard way.
Most applications will not have to change this setting.

As an example, when using `django-polymorphic` it's useful to use a
permission on the base model which applies to all child models. In this
case, the custom function would return the `ContentType` of the base
class for polymorphic models and the regular model `ContentType` for
non-polymorphic classes.

Defaults to `"guardian.ctypes.get_default_content_type"`.

## `GUARDIAN_AUTO_PREFETCH`

!!! abstract "Added in version 2.0.0"

For vanilla deployments using standard `ContentType` interfaces and
default `UserObjectPermission` or `GroupObjectPermission` models,
Guardian can automatically prefetch all User permissions for all object
types. This can be useful when manual prefetching is not feasible due to
a large number of model types resulting in O(n) queries. This setting
may not be compatible with non-standard deployments, and should only be
used when non-prefetched invocations would result in a large number of
queries or when latency is particularly important.

Direct foreign key permission models (models that subclass
`UserObjectPermissionBase` or `GroupObjectPermissionBase` and point at
a single target model through `content_object`) are also included in
the prefetch. Prefetching executes one SQL query for every enabled
direct permission model (for a user, across both the user and group
direct models), even when that model's table has no rows for the user.
The number of queries therefore scales with the number of installed
direct permission models.

!!! warning

    `GUARDIAN_AUTO_PREFETCH` is best suited for deployments with a small
    number of direct permission models. If your deployment defines a
    larger number of them, benchmark the query count and latency with
    and without this setting before enabling it.

Defaults to `False`.

## `GUARDIAN_LEGACY_GLOBAL_PERMS_GROUP_UNION`

!!! abstract "Added in version 3.5.1"

!!! danger "Deprecated, removed in version 3.6.0"

    This setting re-enables the behaviour fixed in
    [GHSA-5729-mvhf-9gq4](https://github.com/django-guardian/django-guardian/security/advisories/GHSA-5729-mvhf-9gq4).
    Use it only as a short-term migration aid.

Before 3.5.1, `get_objects_for_user` with `any_perm=False` returned an object
when the user held a global permission for some of the requested permissions
and one of their groups held *any one* of the remaining permissions on that
object. Since 3.5.1 the user (directly or through groups) must hold *all* of
the remaining permissions on the object.

Set this to `True` to restore the old behaviour. Every call that takes the
legacy path emits a `DeprecationWarning`.

Defaults to `False`.

## `GUARDIAN_LEGACY_INACTIVE_USER_OBJECTS`

!!! abstract "Added in version 3.5.3"

!!! danger "Deprecated, removed in version 3.6.0"

    This setting re-enables the behaviour fixed in
    [#1052](https://github.com/django-guardian/django-guardian/issues/1052).
    Use it only as a short-term migration aid.

Before 3.5.3, `get_objects_for_user` returned objects to inactive users
(`is_active=False`) in the same way as to active ones, and an inactive
superuser got the whole queryset, although `user.has_perm()` denies inactive
users every permission. Since 3.5.3 it returns an empty queryset for them.
This includes the anonymous user: if its row is inactive, anonymous visitors
get no objects either.

Set this to `True` to restore the old behaviour. Every call for an inactive
user then emits a `DeprecationWarning`.

Defaults to `False`.

## `GUARDIAN_ANONYMOUS_USER_CACHE_TTL`

!!! abstract "Added in version 3.1.3"

Sets the cache timeout (in seconds) for the anonymous user. This setting controls
both whether caching is enabled and how long the anonymous user instance will
remain in the cache before being refreshed from the database.

This setting uses Django's cache framework, making it compatible with
all Django cache backends (Redis, Memcached, database cache, etc.)
and supporting distributed deployments.

```python
# No cache (default)
GUARDIAN_ANONYMOUS_USER_CACHE_TTL = 0

# Cache anonymous user for 1 hour
GUARDIAN_ANONYMOUS_USER_CACHE_TTL = 3600

# Cache anonymous user indefinitely (not recommended)
GUARDIAN_ANONYMOUS_USER_CACHE_TTL = -1
```

!!! tip "Performance tuning"

    - For high-traffic applications: Use shorter TTL (300-600 seconds)
    - For stable applications: Use longer TTL (1800-3600 seconds)
    - Consider your cache backend's memory limits when setting TTL

!!! warning "Cache persistence"

    When caching is enabled (TTL > 0 or TTL = -1), the cache persists for the
    specified duration or until the cache backend evicts it. If you manually
    change the anonymous user in the database during runtime (which is not
    recommended), cached entries will not reflect the changes until they expire.

!!! note "Cache backend dependency"

    The actual caching behavior depends on your Django cache
    configuration (`CACHES` setting). When TTL is 0, no caching occurs
    and each call to `get_anonymous_user()` performs a fresh database query.

## `GUARDIAN_USER_OBJ_PERMS_MODEL`

!!! abstract "Added in version 2.0.0"

Allows the default `UserObjectPermission` model to be overridden by a
custom model. The custom model needs to minimally inherit from
`UserObjectPermissionAbstract`. This is only automatically supported
when set at the start of a project. This is NOT supported after the
start of a project. If the dependent libraries do not call
`UserObjectPermission = get_user_obj_perms_model()` for the model, then
the dependent library does not support this feature.

Define a custom user object permission model

```python
from guardian.models import UserObjectPermissionAbstract

class BigUserObjectPermission(UserObjectPermissionAbstract):
id = models.BigAutoField(editable=False, unique=True, primary_key=True)

    class Meta(UserObjectPermissionAbstract.Meta):
        abstract = False
        indexes = [
            *UserObjectPermissionAbstract.Meta.indexes,
            models.Index(fields=['content_type', 'object_pk', 'user']),
        ]
```

Configure guardian to use the custom model in `settings.py` ::

```python
GUARDIAN_USER_OBJ_PERMS_MODEL = "myapp.BigUserObjectPermission"
```


To access the model use `get_user_obj_perms_model()` with no parameters

```python
from guardian.utils import get_user_obj_perms_model
UserObjectPermission = get_user_obj_perms_model()
```

Defaults to `'guardian.UserObjectPermission'`.

## `GUARDIAN_GROUP_OBJ_PERMS_MODEL`

!!! abstract "Added in version 2.0.0"

Allows the default `GroupObjectPermission` model to be overridden by a
custom model. The custom model needs to minimally inherit from
`GroupObjectPermissionAbstract`. This is only automatically supported
when set at the start of a project. This is NOT supported after the
start of a project. If the dependent libraries do not call
`GroupObjectPermission = get_user_obj_perms_model()` for the model, then
the dependent library does not support this feature.

Define a custom user object permission model:

```python
from guardian.models import GroupObjectPermissionAbstract

class BigGroupObjectPermission(GroupObjectPermissionAbstract):
    id = models.BigAutoField(editable=False, unique=True, primary_key=True)

    class Meta(GroupObjectPermissionAbstract.Meta):
        abstract = False
        indexes = [
            *GroupObjectPermissionAbstract.Meta.indexes,
            models.Index(fields=['content_type', 'object_pk', 'group']),
        ]
```

Configure guardian to use the custom model in settings.py
```python
GUARDIAN_GROUP_OBJ_PERMS_MODEL = 'myapp.BigGroupObjectPermission'
```

To access the model use `get_group_obj_perms_model()` with no parameters

```python
from guardian.utils import get_group_obj_perms_model
GroupObjectPermission = get_group_obj_perms_model()
```

Defaults to `'guardian.GroupObjectPermission'`.
