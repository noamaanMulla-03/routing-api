from django.contrib import admin

from trips.models import CensusPlace, Station, USStateBoundary


@admin.register(Station)
class StationAdmin(admin.ModelAdmin):
    list_display = (
        "opis_id", "name", "city", "state", "price_per_gallon",
        "latitude", "longitude", "match_status",
    )
    list_filter = ("match_status", "state", "coordinate_source")
    search_fields = ("opis_id__exact", "name", "city", "address")
    ordering = ("opis_id",)


@admin.register(CensusPlace)
class CensusPlaceAdmin(admin.ModelAdmin):
    list_display = ("name", "state", "geoid", "latitude", "longitude")
    list_filter = ("state",)
    search_fields = ("name", "geoid__exact")
    ordering = ("state", "name", "geoid")


@admin.register(USStateBoundary)
class USStateBoundaryAdmin(admin.ModelAdmin):
    list_display = ("state",)
    ordering = ("state",)
