# Assets/services/monitor.py

import json
import logging

from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone

from Assets.models import Asset, AssetCategory, DesktopAsset, Monitor


logger = logging.getLogger(__name__)

MONITOR_CATEGORY_ID = 4


def generate_monitor_id(hostname):
    """
    Generate IDs such as SYSTEM52-D1, SYSTEM52-D2.
    """

    existing_ids = Monitor.objects.filter(
        hostname__iexact=hostname
    ).values_list("monitor_id", flat=True)

    highest_number = 0

    prefix = f"{hostname}-D"

    for monitor_id in existing_ids:
        if monitor_id.startswith(prefix):
            suffix = monitor_id[len(prefix):]

            if suffix.isdigit():
                highest_number = max(
                    highest_number,
                    int(suffix)
                )

    return f"{prefix}{highest_number + 1}"


def create_monitor_asset(monitor):
    """
    Create or link the central Asset record for an external monitor.

    Assignment values are copied only when the Asset is first created.
    Subsequent hardware syncs never overwrite Asset inventory fields.
    """

    if monitor.monitor_type != "EXTERNAL":
        return None

    if monitor.asset_id:
        return monitor.asset

    category = AssetCategory.objects.get(
        pk=MONITOR_CATEGORY_ID,
        name="Monitor",
        category_type="IT",
        is_active=True
    )

    desktop = (
        DesktopAsset.objects
        .select_related("asset")
        .filter(hostname__iexact=monitor.hostname)
        .first()
    )

    desktop_asset = desktop.asset if desktop else None

    asset = Asset.objects.create(
        asset_tag=None,
        asset_name=(
            monitor.model
            or f"Monitor - {monitor.hostname}"
        ),
        category=category,

        # Hardware identity copied at creation.
        manufacturer=monitor.manufacturer,
        model=monitor.model,
        serial_number=monitor.serial_number,

        # Initial assignment copied from connected desktop.
        location=(
            desktop_asset.location
            if desktop_asset else None
        ),
        workstation=(
            desktop_asset.workstation
            if desktop_asset else None
        ),
        assigned_day_project=(
            desktop_asset.assigned_day_project
            if desktop_asset else None
        ),
        assigned_night_project=(
            desktop_asset.assigned_night_project
            if desktop_asset else None
        ),

        status="IN_USE" if desktop_asset else "IN_STOCK",

        description=(
            f"Automatically detected external monitor. "
            f"Hostname: {monitor.hostname}. "
            f"Monitor ID: {monitor.monitor_id}."
        )
    )

    monitor.asset = asset
    monitor.save(update_fields=["asset", "updated_at"])

    return asset


def sync_monitor_info(request):

    try:
        data = json.loads(request.body)

        if not isinstance(data, dict):
            raise ValueError("Invalid JSON payload.")

    except (json.JSONDecodeError, ValueError):
        return JsonResponse({
            "success": False,
            "message": "Invalid JSON data."
        }, status=400)

    hostname = str(data.get("hostname") or "").strip()
    monitors_data = data.get("monitors")

    if not hostname:
        return JsonResponse({
            "success": False,
            "message": "Hostname is required."
        }, status=400)

    if not isinstance(monitors_data, list):
        return JsonResponse({
            "success": False,
            "message": "Monitors must be a list."
        }, status=400)

    created_count = 0
    updated_count = 0
    linked_asset_count = 0
    skipped_count = 0

    try:
        with transaction.atomic():

            for item in monitors_data:

                if not isinstance(item, dict):
                    skipped_count += 1
                    continue

                # Only physical monitors are accepted.
                if item.get("is_physical") is not True:
                    skipped_count += 1
                    continue

                edid_instance = str(
                    item.get("edid_instance") or ""
                ).strip()

                if not edid_instance:
                    skipped_count += 1
                    continue

                incoming_type = str(
                    item.get("monitor_type") or "UNKNOWN"
                ).upper()

                if incoming_type not in {
                    "INTERNAL", "EXTERNAL", "UNKNOWN"
                }:
                    incoming_type = "UNKNOWN"

                monitor = Monitor.objects.filter(
                    hostname__iexact=hostname,
                    edid_instance=edid_instance
                ).first()

                is_new = monitor is None

                if is_new:
                    monitor = Monitor(
                        hostname=hostname,
                        monitor_id=generate_monitor_id(hostname),
                        edid_instance=edid_instance
                    )

                # Hardware information: update only when a value
                # is supplied by the agent.
                monitor.manufacturer = (
                    item.get("manufacturer")
                    or monitor.manufacturer
                )

                monitor.manufacturer_code = (
                    item.get("manufacturer_code")
                    or monitor.manufacturer_code
                )

                monitor.model = (
                    item.get("model")
                    or monitor.model
                )

                monitor.product_code = (
                    item.get("product_code")
                    or monitor.product_code
                )

                monitor.serial_number = (
                    item.get("serial_number")
                    or monitor.serial_number
                )

                monitor.connection_type = (
                    item.get("connection_type")
                    or monitor.connection_type
                )

                screen_size = item.get("screen_size")

                if screen_size not in (None, ""):
                    try:
                        monitor.screen_size = Decimal(
                            str(screen_size)
                        )
                    except (InvalidOperation, TypeError):
                        logger.warning(
                            "Invalid monitor screen size: %s",
                            screen_size
                        )

                # Do not downgrade a known monitor type to UNKNOWN.
                if (
                    incoming_type != "UNKNOWN"
                    or monitor.monitor_type == "UNKNOWN"
                ):
                    monitor.monitor_type = incoming_type

                monitor.last_sync = timezone.now()

                monitor.save()

                if is_new:
                    created_count += 1
                else:
                    updated_count += 1

                # Only external monitors receive Asset records.
                if monitor.monitor_type == "EXTERNAL":
                    had_asset = bool(monitor.asset_id)

                    create_monitor_asset(monitor)

                    if not had_asset and monitor.asset_id:
                        linked_asset_count += 1

        return JsonResponse({
            "success": True,
            "message": "Monitor information synchronized successfully.",
            "hostname": hostname,
            "created": created_count,
            "updated": updated_count,
            "assets_linked": linked_asset_count,
            "skipped": skipped_count
        })

    except AssetCategory.DoesNotExist:
        logger.exception(
            "Active Monitor IT category (ID %s) was not found.",
            MONITOR_CATEGORY_ID
        )

        return JsonResponse({
            "success": False,
            "message": (
                "Monitor category is missing or inactive. "
                "Check AssetCategory ID 4."
            )
        }, status=500)

    except Exception:
        logger.exception(
            "Monitor synchronization failed for %s",
            hostname
        )

        return JsonResponse({
            "success": False,
            "message": "Monitor synchronization failed."
        }, status=500)