# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tenancy: which wikis a request may see, derived from the caller's identity."""

from .context import TenantNotBoundError, bound_tenant, current_tenant
from .registry import (
    REGISTRY_FILE,
    Registry,
    RegistryError,
    RegistryTenantResolver,
    TenantRecord,
)
from .resolver import (
    MappedTenantResolver,
    NoTenantError,
    SingleTenantResolver,
    TenantResolver,
    load_mapped_resolver,
)
from .tenant import Tenant, TenantConfigError, load_tenant

__all__ = [
    "REGISTRY_FILE",
    "MappedTenantResolver",
    "NoTenantError",
    "Registry",
    "RegistryError",
    "RegistryTenantResolver",
    "SingleTenantResolver",
    "Tenant",
    "TenantConfigError",
    "TenantNotBoundError",
    "TenantRecord",
    "TenantResolver",
    "bound_tenant",
    "current_tenant",
    "load_mapped_resolver",
    "load_tenant",
]
