from django.db import models


class Station(models.Model):
    class MatchStatus(models.TextChoices):
        UNRESOLVED = "unresolved", "Unresolved"
        CONFIRMED = "confirmed", "Confirmed"

    opis_id = models.CharField(max_length=64, unique=True)
    name = models.TextField(blank=True)
    address = models.TextField(blank=True)
    city = models.TextField(blank=True)
    state = models.CharField(max_length=2)
    price_per_gallon = models.DecimalField(max_digits=13, decimal_places=9)
    address_conflict = models.BooleanField(default=False)
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    coordinate_source = models.CharField(max_length=100, blank=True)
    match_status = models.CharField(
        max_length=16, choices=MatchStatus, default=MatchStatus.UNRESOLVED
    )


class CensusPlace(models.Model):
    geoid = models.CharField(max_length=16, primary_key=True)
    state = models.CharField(max_length=2)
    name = models.CharField(max_length=160)
    name_key = models.CharField(max_length=160)
    latitude = models.FloatField()
    longitude = models.FloatField()

    class Meta:
        indexes = [models.Index(fields=["state", "name_key"], name="census_place_lookup")]


class USStateBoundary(models.Model):
    state = models.CharField(max_length=2, primary_key=True)
    geometry = models.JSONField()
