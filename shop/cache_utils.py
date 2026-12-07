from django.core.cache import cache


STOREFRONT_CACHE_TIMEOUT = 60
STOREFRONT_CACHE_KEYS = (
    "storefront:data:customer",
    "storefront:data:retailer",
    "storefront:site-settings",
    "storefront:paystack-enabled",
    "homepage:about",
    "homepage:services",
)


def invalidate_storefront_cache(sender=None, **kwargs):
    cache.delete_many(STOREFRONT_CACHE_KEYS)
