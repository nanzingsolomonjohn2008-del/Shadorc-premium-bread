import re

from django.conf import settings


_FINGERPRINTED_ASSET = re.compile(r"\.[0-9a-f]{12}\.")


class StaticAssetCacheControlMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if (
            not settings.DEBUG
            and response.status_code == 200
            and request.path.startswith(settings.STATIC_URL)
            and _FINGERPRINTED_ASSET.search(request.path)
        ):
            response["Cache-Control"] = "public, max-age=31536000, immutable"
        return response
