from rest_framework.pagination import LimitOffsetPagination


class ResultsPagination(LimitOffsetPagination):
    """Search results in pages: ?limit=24&offset=48. Answers {count, next, previous, results}."""

    default_limit = 24
    max_limit = 100
