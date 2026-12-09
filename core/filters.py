"""Generic filter backends shared by API list views."""

from django.core.exceptions import (
    FieldDoesNotExist,
    FieldError,
    ValidationError as DjangoValidationError,
)
from rest_framework.exceptions import ValidationError
from rest_framework.filters import BaseFilterBackend

# Django ORM lookups that are safe to expose on arbitrary model fields.
# Transforms such as ``__year`` are validated by the ORM when the value is
# applied, so an unparsable date still returns a 400 rather than a 500.
SUPPORTED_LOOKUPS = frozenset({
    "exact", "iexact", "contains", "icontains",
    "startswith", "istartswith", "endswith", "iendswith",
    "gt", "gte", "lt", "lte", "in", "range", "isnull",
    "date", "year", "iso_year", "month", "day", "week", "week_day",
    "iso_week_day", "quarter", "time", "hour", "minute", "second",
    "regex", "iregex",
})

# Never expose credential fields as filterable paths, even when the caller is
# a platform superadmin who can otherwise see every row.
BLOCKED_PATH_SEGMENTS = frozenset({"password"})


class AnyFieldFilterBackend(BaseFilterBackend):
    """Filter and order a queryset on any field or related path.

    Query params are plain ORM lookups::

        ?first_name=ada
        ?last_name__icontains=men
        ?school__name__icontains=spring
        ?student_id__in=A,B,C
        ?ordering=school__name,-last_name

    Every segment of the path is resolved against the model, so unknown
    fields or lookups return a 400 instead of being silently ignored (and
    instead of an ORM error turning into a 500). A path that crosses a
    to-many relation applies ``distinct()`` so rows are not duplicated.

    Views may expose only a subset of paths by setting ``filterable_fields``
    to a set of ORM paths; by default every path reachable from the model is
    allowed. ``filter_aliases`` maps client-friendly names onto ORM paths
    (for example ``{"school_id": "school"}``) for both filtering and
    ordering. Only use the unrestricted default on endpoints whose caller is
    allowed to see every row (for example platform-superadmin listings).
    """

    reserved_params = frozenset({
        "page", "page_size", "search", "ordering", "format", "export",
    })

    def filter_queryset(self, request, queryset, view):
        model = queryset.model
        allowed = getattr(view, "filterable_fields", None)
        aliases = getattr(view, "filter_aliases", {})
        reserved = set(self.reserved_params)
        reserved.add(getattr(view, "pagination_param", "paginate"))

        filters = {}
        traverses_to_many = False
        for param, raw_value in request.query_params.items():
            if param in reserved or raw_value == "":
                continue
            path, lookup = self._split(param)
            path = aliases.get(path, path)
            if allowed is not None and path not in allowed:
                raise ValidationError(
                    {param: f"'{path}' is not a filterable field."}
                )
            traverses_to_many = (
                self._validate_path(model, path, param) or traverses_to_many
            )
            filter_key = path if lookup == "exact" else f"{path}__{lookup}"
            filters[filter_key] = self._coerce(lookup, raw_value, param)

        if filters:
            try:
                queryset = queryset.filter(**filters)
            except DjangoValidationError as exc:
                raise ValidationError({"detail": exc.messages})
            except (FieldError, ValueError, TypeError) as exc:
                raise ValidationError({"detail": str(exc)})

        ordering = request.query_params.get("ordering")
        if ordering:
            terms = []
            for raw_term in ordering.split(","):
                term = raw_term.strip()
                if not term:
                    continue
                descending = term.startswith("-")
                path = term[1:] if descending else term
                path = aliases.get(path, path)
                if allowed is not None and path not in allowed:
                    raise ValidationError(
                        {"ordering": f"'{path}' is not an orderable field."}
                    )
                traverses_to_many = (
                    self._validate_path(model, path, "ordering")
                    or traverses_to_many
                )
                terms.append(f"-{path}" if descending else path)
            if terms:
                queryset = queryset.order_by(*terms)

        return queryset.distinct() if traverses_to_many else queryset

    def _split(self, param):
        """Split ``field__lookup`` into ``(field, lookup)``."""
        parts = param.split("__")
        if len(parts) > 1 and parts[-1] in SUPPORTED_LOOKUPS:
            return "__".join(parts[:-1]), parts[-1]
        return param, "exact"

    def _validate_path(self, model, path, error_key=None):
        """Walk ``path`` through the model, returning True if it is to-many."""
        current = model
        traverses_to_many = False
        segments = path.split("__")
        for index, segment in enumerate(segments):
            if segment in BLOCKED_PATH_SEGMENTS:
                raise ValidationError({
                    error_key or "detail":
                        f"'{segment}' is not a filterable field."
                })
            try:
                field = current._meta.get_field(segment)
            except FieldDoesNotExist:
                raise ValidationError({
                    error_key or "detail":
                        f"Unknown field '{segment}' in '{path}'."
                })
            if field.is_relation:
                if field.one_to_many or field.many_to_many:
                    traverses_to_many = True
                current = field.related_model
            elif index < len(segments) - 1:
                raise ValidationError({
                    error_key or "detail":
                        f"'{segment}' is not a relation in '{path}'."
                })
        return traverses_to_many

    def _coerce(self, lookup, raw_value, param):
        if lookup == "in":
            values = [value for value in raw_value.split(",") if value]
            if not values:
                raise ValidationError({param: "Provide at least one value."})
            return values
        if lookup == "range":
            values = [value for value in raw_value.split(",") if value]
            if len(values) != 2:
                raise ValidationError(
                    {param: "Ranges need two comma-separated values."}
                )
            return values
        if lookup == "isnull":
            return raw_value.strip().lower() in {"1", "true", "yes", "on"}
        return raw_value
