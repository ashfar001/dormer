from django.core.paginator import Paginator


def paginate(request, queryset, per_page=25, page_param='page'):
    """Paginate *queryset* using the request's page param.

    Returns the Page object; templates render it with
    core/partials/pagination.html, which preserves the request's other
    querystring params (filters, search) across page links.
    """
    paginator = Paginator(queryset, per_page)
    page_number = request.GET.get(page_param) or 1
    return paginator.get_page(page_number)
