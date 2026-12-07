from functools import wraps
from hashlib import sha256

from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render


def rate_limit(scope, limit, period):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if request.method != "POST":
                return view_func(request, *args, **kwargs)

            remote_address = request.META.get("REMOTE_ADDR", "unknown")
            client_hash = sha256(remote_address.encode("utf-8")).hexdigest()[:24]
            cache_key = f"rate-limit:{scope}:{client_hash}"
            if cache.add(cache_key, 1, timeout=period):
                attempts = 1
            else:
                try:
                    attempts = cache.incr(cache_key)
                except ValueError:
                    cache.add(cache_key, 1, timeout=period)
                    attempts = 1

            if attempts > limit:
                if request.content_type == "application/json":
                    return JsonResponse(
                        {"error": "Too many requests. Please wait and try again."},
                        status=429,
                    )
                return render(
                    request,
                    "shop/rate_limited.html",
                    status=429,
                )
            return view_func(request, *args, **kwargs)

        return wrapped

    return decorator
