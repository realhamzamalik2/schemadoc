"""Property rules, written by hand from Google's public structured-data documentation.

Checked on 30 December 2026. A tuple means "at least one of these".
"""

from __future__ import annotations

from pydantic import BaseModel

DOCS = "https://developers.google.com/search/docs/appearance/structured-data/"
Need = str | tuple[str, ...]


class TypeRule(BaseModel):
    required: list[Need] = []
    recommended: list[Need] = []
    doc: str = ""
    note: str = ""  # shown once as information when the type is found


RULES: dict[str, TypeRule] = {
    "Product": TypeRule(
        required=["name", ("offers", "review", "aggregateRating")],
        recommended=["image", "description", "brand", ("sku", "mpn", "gtin", "gtin13", "gtin14",
                     "gtin12", "gtin8", "isbn"), "offers"],
        doc=DOCS + "product-snippet",
    ),
    "Offer": TypeRule(
        required=[("price", "priceSpecification")],
        recommended=[("priceCurrency", "priceSpecification"), "availability"],
        doc=DOCS + "product-snippet",
    ),
    "AggregateOffer": TypeRule(
        required=["lowPrice", "priceCurrency"],
        recommended=["highPrice", "offerCount"],
        doc=DOCS + "product-snippet",
    ),
    "AggregateRating": TypeRule(
        required=["ratingValue", ("ratingCount", "reviewCount")],
        doc=DOCS + "review-snippet",
    ),
    "Review": TypeRule(
        required=["author", "reviewRating"],
        recommended=["datePublished"],
        doc=DOCS + "review-snippet",
    ),
    "Organization": TypeRule(
        recommended=["name", "url", "logo", "sameAs"], doc=DOCS + "organization"
    ),
    "WebSite": TypeRule(
        required=["name", "url"],
        doc="https://developers.google.com/search/docs/appearance/site-names",
    ),
    "BreadcrumbList": TypeRule(required=["itemListElement"], doc=DOCS + "breadcrumb"),
    "Article": TypeRule(
        recommended=["headline", "image", "datePublished", "dateModified", "author"],
        doc=DOCS + "article",
    ),
    "LocalBusiness": TypeRule(
        required=["name", "address"],
        recommended=["telephone", "openingHoursSpecification", "geo", "url"],
        doc=DOCS + "local-business",
    ),
    "FAQPage": TypeRule(
        required=["mainEntity"],
        doc="https://schema.org/FAQPage",
        note="Google stopped showing FAQ rich results on 7 May 2026. "
        "The markup is still valid schema.org, but it earns no special display in Google.",
    ),
}

PARENTS = {
    "NewsArticle": "Article",
    "BlogPosting": "Article",
    "TechArticle": "Article",
    "Corporation": "Organization",
    "OnlineStore": "Organization",
    "OnlineBusiness": "Organization",
    "Brand": "",
    **dict.fromkeys(
        ["Store", "Restaurant", "Hotel", "Dentist", "MedicalBusiness", "ClothingStore",
         "ElectronicsStore", "FurnitureStore", "CafeOrCoffeeShop", "ProfessionalService"],
        "LocalBusiness",
    ),
}

# What we would expect on each kind of page. The second value says how strongly.
EXPECTED: dict[str, list[tuple[str, str]]] = {
    "product": [("Product", "warning"), ("BreadcrumbList", "info")],
    "category": [("BreadcrumbList", "info")],
    "article": [("Article", "warning"), ("BreadcrumbList", "info")],
    "home": [("Organization", "warning"), ("WebSite", "warning")],
}

PAGE_TYPE_NAMES = {
    "home": "Home",
    "product": "Product (PDP)",
    "category": "Category (PLP)",
    "article": "Article",
    "faq": "FAQ / help",
    "other": "Other",
}


def base_type(name: str) -> str:
    return PARENTS.get(name) or name
