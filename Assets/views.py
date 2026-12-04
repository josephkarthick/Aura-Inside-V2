
import json
import secrets
import logging

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.shortcuts import render, get_object_or_404
from django.db.models import Q

from .services.cpu import sync_desktop_info
from .services.monitor import sync_monitor_info
from .models import DesktopAsset, Monitor, ComputerUserHistory


logger = logging.getLogger(__name__)


# ============================================================
# COMMON AGENT TOKEN VALIDATION
# ============================================================

def validate_agent_token(request):

    expected_token = getattr(
        settings,
        "DESKTOP_AGENT_API_TOKEN",
        None
    )

    received_token = request.headers.get(
        "X-Agent-Token",
        ""
    )

    return bool(
        expected_token
        and received_token
        and secrets.compare_digest(
            str(expected_token),
            str(received_token)
        )
    )


# ============================================================
# RECEIVE COMPUTER HARDWARE INFORMATION
# ============================================================

@csrf_exempt
@require_POST
def receive_desktop_info(request):

    if not validate_agent_token(request):
        return JsonResponse({
            "success": False,
            "message": "Unauthorized agent."
        }, status=401)

    try:
        data = json.loads(request.body)

        if not isinstance(data, dict):
            raise ValueError("Invalid JSON")

    except (json.JSONDecodeError, ValueError):
        return JsonResponse({
            "success": False,
            "message": "Invalid JSON data."
        }, status=400)

    if not str(data.get("hostname") or "").strip():
        return JsonResponse({
            "success": False,
            "message": "Hostname is required."
        }, status=400)

    try:
        result = sync_desktop_info(data)

        return JsonResponse(result, status=200)

    except Exception:
        logger.exception(
            "Computer hardware synchronization failed"
        )

        return JsonResponse({
            "success": False,
            "message": "Computer synchronization failed."
        }, status=500)


# ============================================================
# RECEIVE MONITOR INFORMATION
# ============================================================

@csrf_exempt
@require_POST
def receive_monitor_info(request):

    if not validate_agent_token(request):
        return JsonResponse({
            "status": "error",
            "message": "Invalid agent token."
        }, status=401)

    return sync_monitor_info(request)


# ============================================================
# COMPUTER / DESKTOP LIST
# ============================================================

def desktop_list(request):

    search = request.GET.get("search", "").strip()

    desktops = DesktopAsset.objects.select_related(
        "asset"
    ).filter(
        asset_type__iexact="Desktop"
    )

    if search:
        desktops = desktops.filter(
            Q(hostname__icontains=search) |
            Q(asset_type__icontains=search) |
            Q(processor__icontains=search) |
            Q(os_installed__icontains=search) |
            Q(logged_in_user__icontains=search) |
            Q(ip_address__icontains=search) |
            Q(asset__asset_tag__icontains=search)
        )

    return render(request, "Assets/desktop_list.html", {
        "desktops": desktops,
        "search_term": search,
        "total_desktops": desktops.count(),
    })


# ============================================================
# COMPUTER DETAIL
# ============================================================

from django.shortcuts import get_object_or_404, render

from .models import (
    DesktopAsset,
    Monitor,
    ComputerUserHistory,
)

from Accounts.models import SecurityGroup
from SpaceView.models import Workstation


# ============================================================
# SHARED LOCATION / WORKSTATION / PROJECT DROPDOWN DATA
# ============================================================

def get_location_workstation_data():
    """
    Shared dropdown data for Desktop, Laptop and other computer asset
    detail pages.

    Workstation.floor is the location source in SpaceView.
    Each workstation carries its Day/Night project allocation.
    """

    projects = list(
        SecurityGroup.objects
        .exclude(project__isnull=True)
        .exclude(project__exact="")
        .values_list("project", flat=True)
        .distinct()
        .order_by("project")
    )

    workstations = list(
        Workstation.objects.filter(
            is_active=True
        ).order_by("floor", "workstation_code")
    )

    workstation_codes = [
        ws.workstation_code for ws in workstations
    ]

    workstation_projects = {
        ws.workstation_code: {
            "day_project": ws.day_project or "",
            "night_project": ws.night_project or "",
        }
        for ws in workstations
    }

    # workstation code -> location. Used by the page JavaScript to
    # filter workstation choices when the asset location changes.
    workstation_locations = {
        ws.workstation_code: (ws.floor or "").strip()
        for ws in workstations
    }

    # location -> workstation codes. Also useful for location-first
    # dropdowns and filtering without another database request.
    location_workstations = {}
    for ws in workstations:
        location = (ws.floor or "").strip() or "Unknown"
        location_workstations.setdefault(location, []).append(
            ws.workstation_code
        )

    return {
        "projects": projects,
        "workstations": workstations,
        "workstation_codes": workstation_codes,
        "workstation_projects": workstation_projects,
        "workstation_locations": workstation_locations,
        "location_workstations": location_workstations,
    }



def desktop_detail(request, pk):

    desktop = get_object_or_404(
        DesktopAsset.objects.select_related('asset'),
        pk=pk
    )

    asset = desktop.asset

    # --------------------------------------------------------
    # MONITORS
    # --------------------------------------------------------
    
    monitors = Monitor.objects.select_related(
        "asset"
    ).filter(
        monitor_type="EXTERNAL"
    ).order_by("hostname", "monitor_id")

    # --------------------------------------------------------
    # OFFICIAL ASSIGNMENT HISTORY
    # --------------------------------------------------------

    assignments = asset.assignment_history.select_related(
        'employee',
        'assigned_by'
    ).all()

    # --------------------------------------------------------
    # AUTOMATICALLY DETECTED WINDOWS USER HISTORY
    # --------------------------------------------------------

    detected_users = ComputerUserHistory.objects.filter(
        computer_id=desktop.pk
    ).select_related(
        'employee'
    ).order_by('-first_seen')

    # --------------------------------------------------------
    # LOCATION / WORKSTATION / PROJECT DROPDOWNS
    # --------------------------------------------------------

    dropdown_data = get_location_workstation_data()

    # --------------------------------------------------------
    # CONTEXT
    # --------------------------------------------------------

    context = {
        'desktop': desktop,
        'asset': asset,
        'monitors': monitors,
        'assignments': assignments,
        'detected_users': detected_users,

        # Asset edit modal: location-filtered workstation choices
        # and automatic Day/Night project selection.
        **dropdown_data,
    }

    return render(
        request,
        'Assets/desktop_detail.html',
        context
    )
    
    
from decimal import Decimal, InvalidOperation
from django.utils.dateparse import parse_date
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from .models import DesktopAsset


@require_POST
def update_desktop_asset(request, pk):

    desktop = get_object_or_404(
        DesktopAsset.objects.select_related('asset'),
        pk=pk
    )

    asset = desktop.asset

    try:
        asset.asset_name = request.POST.get('asset_name', '').strip()
        asset.manufacturer = request.POST.get('manufacturer', '').strip() or None
        asset.model = request.POST.get('model', '').strip() or None
        asset.serial_number = request.POST.get('serial_number', '').strip() or None

        purchase_date = request.POST.get('purchase_date', '').strip()
        warranty_start = request.POST.get('warranty_start', '').strip()
        warranty_end = request.POST.get('warranty_end', '').strip()

        asset.purchase_date = parse_date(purchase_date) if purchase_date else None
        asset.warranty_start = parse_date(warranty_start) if warranty_start else None
        asset.warranty_end = parse_date(warranty_end) if warranty_end else None

        cost = request.POST.get('purchase_cost', '').strip()
        asset.purchase_cost = Decimal(cost) if cost else None

        asset.assigned_day_project = (
            request.POST.get('assigned_day_project', '').strip() or None
        )

        asset.assigned_night_project = (
            request.POST.get('assigned_night_project', '').strip() or None
        )

        asset.workstation = (
            request.POST.get('workstation', '').strip() or None
        )

        asset.location = request.POST.get('location', '').strip() or None
        asset.description = request.POST.get('description', '').strip() or None

        new_status = request.POST.get('status', '')

        valid_statuses = dict(asset.STATUS_CHOICES)

        if new_status not in valid_statuses:
            raise ValueError("Invalid asset status.")

        asset.status = new_status

        if not asset.asset_name:
            raise ValueError("Asset name is required.")

        if asset.purchase_cost is not None and asset.purchase_cost < 0:
            raise ValueError("Purchase cost cannot be negative.")

        if purchase_date and asset.purchase_date is None:
            raise ValueError("Invalid purchase date.")

        if warranty_start and asset.warranty_start is None:
            raise ValueError("Invalid warranty start date.")

        if warranty_end and asset.warranty_end is None:
            raise ValueError("Invalid warranty end date.")

        if asset.warranty_start and asset.warranty_end:
            if asset.warranty_end < asset.warranty_start:
                raise ValueError("Warranty end cannot precede warranty start.")

        asset.save()

        messages.success(request, "Asset information updated successfully.")

    except (ValueError, InvalidOperation, TypeError) as e:
        messages.error(request, str(e))

    return redirect('Assets:desktop_detail', pk=desktop.pk)    


# ============================================================
# LAPTOP LIST
# ============================================================

def laptop_list(request):

    search = request.GET.get("search", "").strip()

    laptops = DesktopAsset.objects.select_related(
        "asset"
    ).filter(
        asset_type__iexact="Laptop"
    )

    if search:
        laptops = laptops.filter(
            Q(hostname__icontains=search) |
            Q(asset_type__icontains=search) |
            Q(processor__icontains=search) |
            Q(os_installed__icontains=search) |
            Q(logged_in_user__icontains=search) |
            Q(ip_address__icontains=search) |
            Q(asset__asset_tag__icontains=search)
        )

    return render(request, "Assets/laptop_list.html", {
        "laptops": laptops,
        "search_term": search,
        "total_laptops": laptops.count(),
    })
    
    
# ============================================================
# LAPTOP DETAIL
# ============================================================

def laptop_detail(request, pk):

    laptop = get_object_or_404(
        DesktopAsset.objects.select_related('asset'),
        pk=pk,
        asset_type__iexact="Laptop"
    )

    asset = laptop.asset

    # --------------------------------------------------------
    # MONITORS
    # --------------------------------------------------------

    monitors = Monitor.objects.filter(
        hostname__iexact=laptop.hostname
    ).order_by('monitor_id')

    # --------------------------------------------------------
    # OFFICIAL ASSIGNMENT HISTORY
    # --------------------------------------------------------

    assignments = asset.assignment_history.select_related(
        'employee',
        'assigned_by'
    ).all()

    # --------------------------------------------------------
    # AUTOMATICALLY DETECTED WINDOWS USER HISTORY
    # --------------------------------------------------------

    detected_users = ComputerUserHistory.objects.filter(
        computer_id=laptop.pk
    ).select_related(
        'employee'
    ).order_by('-first_seen')

    # --------------------------------------------------------
    # LOCATION / WORKSTATION / PROJECT DROPDOWNS
    # --------------------------------------------------------

    dropdown_data = get_location_workstation_data()

    # --------------------------------------------------------
    # CONTEXT
    # --------------------------------------------------------

    context = {
        'laptop': laptop,
        'asset': asset,
        'monitors': monitors,
        'assignments': assignments,
        'detected_users': detected_users,

        # Asset edit modal: same location-filtered dropdown behavior
        # as Desktop, including automatic Day/Night project mapping.
        **dropdown_data,
    }

    return render(
        request,
        'Assets/laptop_detail.html',
        context
    )


# ============================================================
# UPDATE LAPTOP ASSET
# ============================================================

@require_POST
def update_laptop_asset(request, pk):

    laptop = get_object_or_404(
        DesktopAsset.objects.select_related('asset'),
        pk=pk,
        asset_type__iexact="Laptop"
    )

    asset = laptop.asset

    try:
        asset.asset_name = request.POST.get('asset_name', '').strip()
        asset.manufacturer = request.POST.get('manufacturer', '').strip() or None
        asset.model = request.POST.get('model', '').strip() or None
        asset.serial_number = request.POST.get('serial_number', '').strip() or None

        purchase_date = request.POST.get('purchase_date', '').strip()
        warranty_start = request.POST.get('warranty_start', '').strip()
        warranty_end = request.POST.get('warranty_end', '').strip()

        asset.purchase_date = parse_date(purchase_date) if purchase_date else None
        asset.warranty_start = parse_date(warranty_start) if warranty_start else None
        asset.warranty_end = parse_date(warranty_end) if warranty_end else None

        cost = request.POST.get('purchase_cost', '').strip()
        asset.purchase_cost = Decimal(cost) if cost else None

        asset.assigned_day_project = (
            request.POST.get('assigned_day_project', '').strip() or None
        )

        asset.assigned_night_project = (
            request.POST.get('assigned_night_project', '').strip() or None
        )

        asset.workstation = (
            request.POST.get('workstation', '').strip() or None
        )

        asset.location = (
            request.POST.get('location', '').strip() or None
        )

        asset.description = (
            request.POST.get('description', '').strip() or None
        )

        new_status = request.POST.get('status', '')

        valid_statuses = dict(asset.STATUS_CHOICES)

        if new_status not in valid_statuses:
            raise ValueError("Invalid asset status.")

        asset.status = new_status

        if not asset.asset_name:
            raise ValueError("Asset name is required.")

        if asset.purchase_cost is not None and asset.purchase_cost < 0:
            raise ValueError("Purchase cost cannot be negative.")

        if purchase_date and asset.purchase_date is None:
            raise ValueError("Invalid purchase date.")

        if warranty_start and asset.warranty_start is None:
            raise ValueError("Invalid warranty start date.")

        if warranty_end and asset.warranty_end is None:
            raise ValueError("Invalid warranty end date.")

        if asset.warranty_start and asset.warranty_end:
            if asset.warranty_end < asset.warranty_start:
                raise ValueError(
                    "Warranty end cannot precede warranty start."
                )

        asset.save()

        messages.success(
            request,
            "Laptop asset information updated successfully."
        )

    except (ValueError, InvalidOperation, TypeError) as e:
        messages.error(request, str(e))

    return redirect(
        'Assets:laptop_detail',
        pk=laptop.pk
    )
    
# ============================================================
# MONITOR LIST
# ============================================================


def monitor_list(request):

    search = request.GET.get("search", "").strip()

    monitors = Monitor.objects.filter(
        monitor_type="EXTERNAL"
    ).order_by("hostname", "monitor_id")

    if search:
        monitors = monitors.filter(
            Q(hostname__icontains=search) |
            Q(monitor_id__icontains=search) |
            Q(manufacturer__icontains=search) |
            Q(model__icontains=search) |
            Q(serial_number__icontains=search)
        )

    return render(request, "Assets/monitor_list.html", {
        "monitors": monitors,
        "search_term": search,
        "total_monitors": monitors.count(),
    })

# ============================================================
# MONITOR DETAIL
# ============================================================

def monitor_detail(request, pk):

    monitor = get_object_or_404(
        Monitor.objects.select_related(
            "asset",
            "asset__category"
        ),
        pk=pk
    )

    asset = monitor.asset

    assignments = (
        asset.assignment_history.select_related(
            "employee",
            "assigned_by"
        ).all()
        if asset else []
    )

    dropdown_data = get_location_workstation_data()

    return render(
        request,
        "Assets/monitor_detail.html",
        {
            "monitor": monitor,
            "asset": asset,
            "assignments": assignments,
            **dropdown_data,
        }
    )


# ============================================================
# UPDATE MONITOR ASSET INFORMATION
# ============================================================

@require_POST
def update_monitor_asset(request, pk):

    monitor = get_object_or_404(
        Monitor.objects.select_related("asset"),
        pk=pk
    )

    asset = monitor.asset

    if not asset:
        messages.error(
            request,
            "This monitor is not linked to an Asset record. "
            "Please synchronize the monitor first."
        )
        return redirect(
            "Assets:monitor_detail",
            pk=monitor.pk
        )

    try:
        with transaction.atomic():

            asset = Asset.objects.select_for_update().get(
                pk=asset.pk
            )

            # ------------------------------------------------
            # ASSET TAG
            # ------------------------------------------------

            asset_tag = request.POST.get(
                "asset_tag", ""
            ).strip()

            if asset_tag:
                duplicate = Asset.objects.filter(
                    asset_tag__iexact=asset_tag
                ).exclude(
                    pk=asset.pk
                ).exists()

                if duplicate:
                    raise ValueError(
                        f"Asset Tag '{asset_tag}' is already in use."
                    )

            asset.asset_tag = asset_tag or None

            # ------------------------------------------------
            # BASIC INFORMATION
            # ------------------------------------------------

            asset.asset_name = request.POST.get(
                "asset_name", ""
            ).strip()

            if not asset.asset_name:
                raise ValueError("Asset name is required.")

            # Manufacturer, model and serial number are
            # maintained by the hardware synchronization agent.
            # Do not update them from this form.

            # ------------------------------------------------
            # PURCHASE INFORMATION
            # ------------------------------------------------

            purchase_date = request.POST.get(
                "purchase_date", ""
            ).strip()

            warranty_start = request.POST.get(
                "warranty_start", ""
            ).strip()

            warranty_end = request.POST.get(
                "warranty_end", ""
            ).strip()

            cost = request.POST.get(
                "purchase_cost", ""
            ).strip()

            asset.purchase_date = (
                parse_date(purchase_date)
                if purchase_date else None
            )

            asset.warranty_start = (
                parse_date(warranty_start)
                if warranty_start else None
            )

            asset.warranty_end = (
                parse_date(warranty_end)
                if warranty_end else None
            )

            asset.purchase_cost = (
                Decimal(cost) if cost else None
            )

            if cost and asset.purchase_cost is None:
                raise ValueError("Invalid purchase cost.")

            if (
                asset.purchase_cost is not None
                and asset.purchase_cost < 0
            ):
                raise ValueError(
                    "Purchase cost cannot be negative."
                )

            if purchase_date and asset.purchase_date is None:
                raise ValueError("Invalid purchase date.")

            if warranty_start and asset.warranty_start is None:
                raise ValueError("Invalid warranty start date.")

            if warranty_end and asset.warranty_end is None:
                raise ValueError("Invalid warranty end date.")

            if (
                asset.warranty_start
                and asset.warranty_end
                and asset.warranty_end < asset.warranty_start
            ):
                raise ValueError(
                    "Warranty end cannot precede warranty start."
                )

            # ------------------------------------------------
            # LOCATION / WORKSTATION / PROJECT
            # ------------------------------------------------

            asset.location = (
                request.POST.get("location", "").strip() or None
            )

            asset.workstation = (
                request.POST.get("workstation", "").strip() or None
            )

            asset.assigned_day_project = (
                request.POST.get(
                    "assigned_day_project", ""
                ).strip() or None
            )

            asset.assigned_night_project = (
                request.POST.get(
                    "assigned_night_project", ""
                ).strip() or None
            )

            # ------------------------------------------------
            # DESCRIPTION / STATUS
            # ------------------------------------------------

            asset.description = (
                request.POST.get("description", "").strip() or None
            )

            new_status = request.POST.get("status", "")

            valid_statuses = dict(asset.STATUS_CHOICES)

            if new_status not in valid_statuses:
                raise ValueError("Invalid asset status.")

            asset.status = new_status

            # ------------------------------------------------
            # SAVE
            # ------------------------------------------------

            asset.save()

        messages.success(
            request,
            "Monitor asset information updated successfully."
        )

    except (ValueError, InvalidOperation, TypeError) as e:
        messages.error(request, str(e))

    except IntegrityError:
        messages.error(
            request,
            "This Asset Tag is already assigned to another asset."
        )

    return redirect(
        "Assets:monitor_detail",
        pk=monitor.pk
    )



from django.http import HttpResponse
from django.db.models import Q
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from datetime import datetime


def export_desktops_excel(request):

    search = request.GET.get("search", "").strip()

    desktops = DesktopAsset.objects.select_related("asset").filter(
        asset_type__iexact="Desktop"
    ).order_by("hostname")

    # Apply the same search filter as desktop_list
    if search:
        desktops = desktops.filter(
            Q(hostname__icontains=search) |
            Q(asset_type__icontains=search) |
            Q(processor__icontains=search) |
            Q(os_installed__icontains=search) |
            Q(logged_in_user__icontains=search) |
            Q(ip_address__icontains=search) |
            Q(asset__asset_tag__icontains=search)
        )

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Desktop Details"

    # Collect all DesktopAsset fields except the related Asset field
    desktop_fields = [
        field for field in DesktopAsset._meta.concrete_fields
        if field.name != "asset"
    ]

    # Collect all related Asset fields
    asset_fields = []
    if desktops.exists() and desktops.first().asset:
        asset_fields = list(
            desktops.first().asset._meta.concrete_fields
        )

    # Build column headers
    headers = []

    for field in desktop_fields:
        headers.append(field.verbose_name.title())

    for field in asset_fields:
        headers.append(f"Asset - {field.verbose_name.title()}")

    worksheet.append(headers)

    # Header styling
    for cell in worksheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill(
            start_color="1F4E78",
            end_color="1F4E78",
            fill_type="solid"
        )
        cell.alignment = Alignment(
            horizontal="center",
            vertical="center"
        )

    # Convert values safely for Excel
    def get_field_value(obj, field):

        if obj is None:
            return ""

        value = getattr(obj, field.name, None)

        if value is None:
            return ""

        if field.is_relation and field.many_to_one:
            return str(value) if value else ""

        if isinstance(value, (datetime,)):
            return value.replace(tzinfo=None)

        return str(value) if not isinstance(
            value, (int, float, bool)
        ) else value

    # Add desktop records
    for desktop in desktops:

        row = []

        for field in desktop_fields:
            row.append(get_field_value(desktop, field))

        asset = desktop.asset

        for field in asset_fields:
            row.append(get_field_value(asset, field))

        worksheet.append(row)

    # Formatting
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = worksheet.dimensions

    for column_cells in worksheet.columns:
        max_length = 0
        column_letter = get_column_letter(
            column_cells[0].column
        )

        for cell in column_cells:
            cell.alignment = Alignment(
                vertical="top",
                wrap_text=True
            )

            if cell.value is not None:
                max_length = max(
                    max_length,
                    len(str(cell.value))
                )

        worksheet.column_dimensions[column_letter].width = min(
            max_length + 3, 55
        )

    # Excel response
    response = HttpResponse(
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
    )

    filename = f"Desktop_Inventory_{datetime.now():%Y%m%d_%H%M%S}.xlsx"

    response["Content-Disposition"] = (
        f'attachment; filename="{filename}"'
    )

    workbook.save(response)

    return response