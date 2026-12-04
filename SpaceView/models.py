from django.db import models
class Workstation(models.Model):

    FLOOR_CHOICES = [
        ("eighth", "Guna Complex - Eighth Floor"),
        ("second", "Second Map"),
    ]

    workstation_code = models.CharField(max_length=20, unique=True)
    floor = models.CharField(max_length=20, choices=FLOOR_CHOICES)

    x_position = models.FloatField()
    y_position = models.FloatField()

    assigned_asset_id = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        db_index=True
    )

    day_project = models.CharField(
        max_length=255,
        blank=True,
        null=True
    )

    night_project = models.CharField(
        max_length=255,
        blank=True,
        null=True
    )

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["workstation_code"]
        unique_together = ("floor", "workstation_code")

    def __str__(self):
        return self.workstation_code
