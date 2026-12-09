"""Bug task scanning, extraction, filtering, and state merging."""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

SERIES_TARGET_REGEX = re.compile(r"\(Ubuntu\s+([A-Za-z0-9_.-]+)\)", re.IGNORECASE)
PACKAGE_TARGET_REGEX = re.compile(r"^([a-z0-9+.-]+)\s+\(Ubuntu", re.IGNORECASE)


def extract_package_name(target: str = "", lp_task: Any = None) -> str | None:
    """Extract source package name (e.g. 'linux-firmware') from a task or target string."""
    if lp_task is not None:
        try:
            spn = getattr(lp_task, "source_package_name", None)
            if spn:
                return str(spn).strip().lower()
        except Exception:
            pass
    if target:
        m = PACKAGE_TARGET_REGEX.match(target.strip())
        if m:
            return m.group(1).lower()
    return None


def extract_series_name(target: str = "", lp_task: Any = None) -> str | None:
    """Extract release series name (e.g. 'noble') from a task or target string.

    Returns None for development release tasks (e.g. 'pkg (Ubuntu)').
    """
    if lp_task is not None:
        try:
            ds = getattr(lp_task, "distro_series", None)
            if ds is not None:
                ds_name = getattr(ds, "name", None)
                if isinstance(ds_name, str) and ds_name:
                    return ds_name.lower()
        except Exception:
            pass

        try:
            ds_link = getattr(lp_task, "distro_series_link", None)
            if isinstance(ds_link, str) and ds_link:
                parts = ds_link.rstrip("/").split("/")
                if parts:
                    return parts[-1].lower()
        except Exception:
            pass

    if target:
        m = SERIES_TARGET_REGEX.search(target)
        if m:
            return m.group(1).lower()

    return None


ALL_LAUNCHPAD_STATUSES = [
    "New",
    "Incomplete",
    "Opinion",
    "Invalid",
    "Won't Fix",
    "Expired",
    "Confirmed",
    "Triaged",
    "In Progress",
    "Deferred",
    "Fix Committed",
    "Fix Released",
]

CLOSED_STATUSES = {
    "Fix Released",
    "Invalid",
    "Won't Fix",
    "Expired",
    "Opinion",
}

IGNORED_TAGS = {
    "kernel-release-tracking-bug",
}


@dataclass
class TaskRecord:
    """Record representing a single Launchpad bug task."""

    target: str
    target_display: str
    status: str
    is_complete: bool
    importance: str = "Undecided"
    series: str | None = None
    assignee: str | None = None
    web_link: str = ""
    date_created: str | None = None
    date_closed: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskRecord:
        target = data.get("target", "")
        target_display = data.get("target_display", target)
        series = data.get("series") or extract_series_name(f"{target} {target_display}")
        return cls(
            target=target,
            target_display=target_display,
            status=data.get("status", "Unknown"),
            is_complete=data.get("is_complete", False),
            importance=data.get("importance", "Undecided"),
            series=series,
            assignee=data.get("assignee"),
            web_link=data.get("web_link", ""),
            date_created=data.get("date_created"),
            date_closed=data.get("date_closed"),
        )


@dataclass
class BugRecord:
    """Record representing an aggregated Launchpad bug."""

    id: int
    title: str
    web_link: str
    package: str
    packages: list[str] = field(default_factory=list)
    date_created: str = ""
    date_last_updated: str = ""
    last_activity_time: str = ""
    last_activity_summary: str | None = None
    owner: str = ""
    tags: list[str] = field(default_factory=list)
    tasks: list[TaskRecord] = field(default_factory=list)
    has_activity_after_incomplete: bool = False

    @property
    def open_tasks(self) -> list[TaskRecord]:
        return [t for t in self.tasks if not t.is_complete]

    @property
    def closed_tasks(self) -> list[TaskRecord]:
        return [t for t in self.tasks if t.is_complete]

    @property
    def is_closed(self) -> bool:
        """A closed bug can not have any non-closed bug tasks."""
        return is_bug_closed(self.tasks)

    @property
    def open_series(self) -> list[str]:
        """Return sorted unique series names for tasks that are currently open."""
        series_set = set()
        for t in self.tasks:
            if not t.is_complete and t.series:
                series_set.add(t.series.lower())
        return sorted(series_set)

    @property
    def all_series(self) -> list[str]:
        """Return sorted unique series names for all tasks on this bug."""
        series_set = set()
        for t in self.tasks:
            if t.series:
                series_set.add(t.series.lower())
        return sorted(series_set)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["tasks"] = [t.to_dict() for t in self.tasks]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BugRecord:
        tasks = [TaskRecord.from_dict(t) for t in data.get("tasks", [])]
        return cls(
            id=int(data["id"]),
            title=data.get("title", ""),
            web_link=data.get("web_link", f"https://bugs.launchpad.net/bugs/{data['id']}"),
            package=data.get("package", "unknown"),
            packages=data.get("packages", [data.get("package", "unknown")]),
            date_created=data.get("date_created", ""),
            date_last_updated=data.get("date_last_updated", ""),
            last_activity_time=data.get("last_activity_time", data.get("date_last_updated", "")),
            last_activity_summary=data.get("last_activity_summary"),
            owner=data.get("owner", "Unknown"),
            tags=data.get("tags", []),
            tasks=tasks,
            has_activity_after_incomplete=bool(data.get("has_activity_after_incomplete", False)),
        )


def is_ubuntu_task(task: Any) -> bool:
    """Determine whether a bug task is targeted at Ubuntu or an Ubuntu series.

    Non-Ubuntu tasks (upstream projects, other distributions) are ignored.
    """
    if isinstance(task, TaskRecord):
        target = task.target
        target_display = task.target_display
        web_link = task.web_link
    elif isinstance(task, dict):
        target = str(task.get("target", ""))
        target_display = str(task.get("target_display", ""))
        web_link = str(task.get("web_link", ""))
    else:
        target = str(getattr(task, "bug_target_name", "") or "")
        target_display = str(getattr(task, "bug_target_display_name", "") or "")
        web_link = str(getattr(task, "web_link", "") or "")

    target_combined = f"{target} {target_display}".lower()
    if "(ubuntu" in target_combined:
        return True
    if target.strip().lower() == "ubuntu" or target_display.strip().lower() == "ubuntu":
        return True
    if "/ubuntu" in web_link.lower():
        return True

    distro_link = getattr(task, "distribution_link", None)
    if isinstance(distro_link, str) and "/ubuntu" in distro_link.lower():
        return True

    return False


def is_bug_closed(tasks: list[TaskRecord | dict[str, Any] | Any]) -> bool:
    """Determine if a bug is closed.

    Rule: Ignore non-Ubuntu tasks. A closed bug cannot have any non-closed Ubuntu bug tasks.
    Therefore, if ANY Ubuntu task is not complete, the bug is NOT closed.
    If all Ubuntu tasks are complete (or no Ubuntu tasks exist), the bug is considered closed.
    """
    ubuntu_tasks = [t for t in tasks if is_ubuntu_task(t)]
    if not ubuntu_tasks:
        return True

    for t in ubuntu_tasks:
        if isinstance(t, TaskRecord):
            complete = t.is_complete
        elif isinstance(t, dict):
            complete = t.get("is_complete", False)
        elif hasattr(t, "is_complete"):
            complete = bool(t.is_complete)
        else:
            status = getattr(t, "status", None) or (t.get("status") if isinstance(t, dict) else None)
            complete = status in CLOSED_STATUSES

        if not complete:
            return False

    return True


def extract_task_record(lp_task: Any) -> TaskRecord:
    """Extract a clean TaskRecord from a Launchpad bug_task object."""
    assignee_name: str | None = None
    try:
        if getattr(lp_task, "assignee", None):
            assignee_name = lp_task.assignee.display_name or lp_task.assignee.name
    except Exception:
        assignee_name = None

    date_created = None
    if getattr(lp_task, "date_created", None):
        date_created = lp_task.date_created.isoformat()

    date_closed = None
    if getattr(lp_task, "date_closed", None):
        date_closed = lp_task.date_closed.isoformat()

    importance = str(getattr(lp_task, "importance", "Undecided") or "Undecided")
    target = getattr(lp_task, "bug_target_name", "")
    target_display = getattr(lp_task, "bug_target_display_name", target)
    series = extract_series_name(f"{target} {target_display}", lp_task=lp_task)

    return TaskRecord(
        target=target,
        target_display=target_display,
        status=getattr(lp_task, "status", "Unknown"),
        is_complete=bool(getattr(lp_task, "is_complete", False)),
        importance=importance,
        series=series,
        assignee=assignee_name,
        web_link=getattr(lp_task, "web_link", ""),
        date_created=date_created,
        date_closed=date_closed,
    )


def extract_last_activity(lp_bug: Any) -> tuple[str, str | None]:
    """Determine the timestamp and human-readable summary of the latest activity on a bug."""
    candidates: list[datetime] = []

    date_created = getattr(lp_bug, "date_created", None)
    if isinstance(date_created, datetime):
        candidates.append(date_created)

    date_updated = getattr(lp_bug, "date_last_updated", None)
    if isinstance(date_updated, datetime):
        candidates.append(date_updated)

    date_msg = getattr(lp_bug, "date_last_message", None)
    if isinstance(date_msg, datetime):
        candidates.append(date_msg)

    activity_summary: str | None = None
    try:
        activity_entries = list(getattr(lp_bug, "activity", []))
        if activity_entries:
            last = activity_entries[-1]
            if isinstance(last.datechanged, datetime):
                candidates.append(last.datechanged)
            who = ""
            if getattr(last, "person_link", None):
                who = last.person_link.split("~")[-1]
            change = getattr(last, "whatchanged", "")
            new_val = getattr(last, "newvalue", "") or ""
            if change:
                activity_summary = f"{change}: {new_val}" if new_val else f"{change} updated"
                if who:
                    activity_summary = f"{activity_summary} by {who}"
    except Exception as e:
        logger.debug("Could not fetch bug activity for #%s: %s", getattr(lp_bug, "id", "?"), e)

    latest_dt = max(candidates) if candidates else datetime.now(UTC)
    if not activity_summary:
        if date_msg and date_updated and date_msg >= date_updated:
            activity_summary = "New comment posted"
        else:
            activity_summary = "Bug details updated"

    return latest_dt.isoformat(), activity_summary


def detect_activity_after_incomplete(lp_bug: Any, task_records: list[TaskRecord]) -> bool:
    """Detect if activity occurred after an open task was marked Incomplete.

    This indicates someone may have provided requested information, requiring review.
    """
    has_open_incomplete = any(t.status.lower().startswith("incomplete") and not t.is_complete for t in task_records)
    if not has_open_incomplete:
        return False

    incomplete_dt: datetime | None = None
    try:
        activity_entries = list(getattr(lp_bug, "activity", []))
        for act in activity_entries:
            change = str(getattr(act, "whatchanged", "")).lower()
            new_val = str(getattr(act, "newvalue", "")).lower()
            if "status" in change and new_val.startswith("incomplete"):
                dt = getattr(act, "datechanged", None)
                if isinstance(dt, datetime):
                    if incomplete_dt is None or dt > incomplete_dt:
                        incomplete_dt = dt
    except Exception as e:
        logger.debug("Could not inspect activity for incomplete tasks on #%s: %s", getattr(lp_bug, "id", "?"), e)

    threshold = timedelta(seconds=60)

    if incomplete_dt is None:
        date_created = getattr(lp_bug, "date_created", None)
        date_msg = getattr(lp_bug, "date_last_message", None)
        if isinstance(date_msg, datetime) and isinstance(date_created, datetime):
            return (date_msg - date_created).total_seconds() > 300
        return False

    date_msg = getattr(lp_bug, "date_last_message", None)
    if isinstance(date_msg, datetime) and (date_msg - incomplete_dt) > threshold:
        return True

    try:
        for act in getattr(lp_bug, "activity", []):
            act_dt = getattr(act, "datechanged", None)
            if isinstance(act_dt, datetime) and (act_dt - incomplete_dt) > threshold:
                return True
    except Exception:
        pass

    date_updated = getattr(lp_bug, "date_last_updated", None)
    if isinstance(date_updated, datetime) and (date_updated - incomplete_dt) > threshold:
        return True

    return False


def short_error(e: Exception) -> str:
    """Return the first line of an exception message (HTTP errors include full response dumps)."""
    lines = str(e).strip().splitlines()
    return lines[0] if lines else type(e).__name__


def build_fallback_task_records(tasks: list[Any]) -> list[TaskRecord]:
    """Convert Launchpad tasks and/or TaskRecords into a de-duplicated list of Ubuntu TaskRecords.

    Later entries override earlier ones with the same target.
    """
    by_target: dict[str, TaskRecord] = {}
    for t in tasks:
        if not is_ubuntu_task(t):
            continue
        record = t if isinstance(t, TaskRecord) else extract_task_record(t)
        by_target[record.target] = record
    return list(by_target.values())


def extract_bug_record(
    lp_bug: Any,
    matched_packages: set[str] | None = None,
    fallback_tasks: list[Any] | None = None,
) -> BugRecord | None:
    """Extract a BugRecord from a Launchpad bug object.

    Returns None if the bug is closed (i.e. has zero non-closed tasks),
    if the bug has been marked as a duplicate of another bug, or if it
    has an ignored tag.

    `fallback_tasks` (Launchpad tasks and/or TaskRecords, e.g. from the
    package-level searches) are used when the bug's full task list cannot
    be read. This happens anonymously for bugs with tasks on private
    targets, such as the huge CVE tracker bugs with ESM tasks (HTTP 401).
    """
    dup_link = getattr(lp_bug, "duplicate_of_link", None)
    if dup_link:
        logger.debug("Bug #%s is a duplicate of %s; ignoring", lp_bug.id, str(dup_link).rsplit("/", 1)[-1])
        return None

    tags = [str(t) for t in getattr(lp_bug, "tags", [])]
    ignored = [t for t in tags if t.lower() in IGNORED_TAGS]
    if ignored:
        logger.debug("Bug #%s has ignored tag (%s); ignoring", lp_bug.id, ", ".join(ignored))
        return None

    try:
        raw_tasks = [t for t in getattr(lp_bug, "bug_tasks", []) if is_ubuntu_task(t)]
        task_records = [extract_task_record(t) for t in raw_tasks]
    except Exception as e:
        if fallback_tasks is None:
            raise
        task_records = build_fallback_task_records(fallback_tasks)
        logger.info(
            "Bug #%s: could not read full task list (%s); using %d task(s) from package searches",
            lp_bug.id,
            short_error(e),
            len(task_records),
        )

    # Enforce rule: Ignore closed bugs. A closed bug cannot have any non-closed Ubuntu bug tasks.
    if is_bug_closed(task_records):
        logger.debug("Bug #%s is closed (all Ubuntu tasks complete); ignoring", lp_bug.id)
        return None

    last_activity_time, last_activity_summary = extract_last_activity(lp_bug)
    has_activity_after_incomplete = detect_activity_after_incomplete(lp_bug, task_records)

    owner_name = "Unknown"
    try:
        if getattr(lp_bug, "owner", None):
            owner_name = lp_bug.owner.display_name or lp_bug.owner.name
    except Exception:
        pass

    task_pkgs = {pkg for t in task_records if (pkg := extract_package_name(t.target))}
    open_task_pkgs = {pkg for t in task_records if not t.is_complete and (pkg := extract_package_name(t.target))}

    if matched_packages:
        # Prioritize packages with open tasks, fallback to any tasks on the bug
        valid_pkgs = {p for p in matched_packages if p in open_task_pkgs}
        if not valid_pkgs:
            valid_pkgs = {p for p in matched_packages if p in task_pkgs}
        selected_pkgs = valid_pkgs if valid_pkgs else matched_packages
        matched_pkgs = sorted(selected_pkgs)
    else:
        selected_pkgs = open_task_pkgs or task_pkgs
        matched_pkgs = sorted(selected_pkgs) if selected_pkgs else ["unknown"]

    primary_pkg = matched_pkgs[0] if matched_pkgs else "unknown"

    date_created = getattr(lp_bug, "date_created", None)
    date_last_updated = getattr(lp_bug, "date_last_updated", None)

    return BugRecord(
        id=int(lp_bug.id),
        title=str(getattr(lp_bug, "title", "")),
        web_link=str(getattr(lp_bug, "web_link", f"https://bugs.launchpad.net/bugs/{lp_bug.id}")),
        package=primary_pkg,
        packages=matched_pkgs,
        date_created=date_created.isoformat() if isinstance(date_created, datetime) else "",
        date_last_updated=date_last_updated.isoformat() if isinstance(date_last_updated, datetime) else "",
        last_activity_time=last_activity_time,
        last_activity_summary=last_activity_summary,
        owner=owner_name,
        tags=tags,
        tasks=task_records,
        has_activity_after_incomplete=has_activity_after_incomplete,
    )


def scan_full(
    ubuntu: Any,
    packages: list[str],
    series_list: list[str],
) -> dict[str, dict[str, Any]]:
    """Perform a full scan for all non-closed bugs across specified packages and active series."""
    logger.info("Starting full scan across %d packages and %d series...", len(packages), len(series_list))
    bug_objects: dict[int, Any] = {}
    bug_matched_packages: dict[int, set[str]] = {}
    bug_search_tasks: dict[int, list[Any]] = {}

    series_objects: list[Any] = []
    for s_name in series_list:
        try:
            s_obj = ubuntu.getSeries(name_or_version=s_name)
            if s_obj:
                series_objects.append(s_obj)
        except Exception as e:
            logger.debug("Series %s could not be loaded: %s", s_name, e)

    for idx, pkg_name in enumerate(packages, 1):
        logger.info("[%d/%d] Scanning open tasks for %s...", idx, len(packages), pkg_name)

        # 1. Distro-level package tasks
        try:
            sp = ubuntu.getSourcePackage(name=pkg_name)
            if sp:
                for task in sp.searchTasks():
                    bug = task.bug
                    b_id = int(bug.id)
                    bug_objects[b_id] = bug
                    bug_matched_packages.setdefault(b_id, set()).add(pkg_name)
                    bug_search_tasks.setdefault(b_id, []).append(task)
        except Exception as e:
            logger.warning("Failed scanning distro tasks for %s: %s", pkg_name, e)

        # 2. Active series-level package tasks
        for s_obj in series_objects:
            try:
                s_sp = s_obj.getSourcePackage(name=pkg_name)
                if s_sp:
                    for task in s_sp.searchTasks():
                        bug = task.bug
                        b_id = int(bug.id)
                        bug_objects[b_id] = bug
                        bug_matched_packages.setdefault(b_id, set()).add(pkg_name)
                        bug_search_tasks.setdefault(b_id, []).append(task)
            except Exception as e:
                logger.debug("Failed scanning %s on series %s: %s", pkg_name, getattr(s_obj, "name", "?"), e)

    logger.info("Found %d candidate bugs with open tasks. Extracting full bug records...", len(bug_objects))

    results: dict[str, dict[str, Any]] = {}
    for idx, (b_id, bug_obj) in enumerate(bug_objects.items(), 1):
        if idx % 10 == 0 or idx == len(bug_objects):
            logger.info("Processing bug records: %d/%d...", idx, len(bug_objects))

        matched_pkgs = bug_matched_packages.get(b_id, set())
        try:
            record = extract_bug_record(bug_obj, matched_pkgs, fallback_tasks=bug_search_tasks.get(b_id, []))
        except Exception as e:
            logger.warning("Failed to extract bug #%d; skipping: %s", b_id, short_error(e))
            continue
        if record is not None:
            results[str(b_id)] = record.to_dict()

    logger.info("Full scan complete. %d non-closed bugs retained.", len(results))
    return results


def scan_incremental(
    ubuntu: Any,
    packages: list[str],
    series_list: list[str],
    existing_bugs: dict[str, dict[str, Any]],
    since_utc: datetime,
    lp: Any | None = None,
) -> dict[str, dict[str, Any]]:
    """Perform an incremental scan for bugs modified since `since_utc`.

    Updates modified bugs, adds new bugs, and removes bugs that have closed,
    been marked as duplicates, or been retargeted away from the monitored
    packages since the last scan.
    """
    logger.info("Starting incremental scan for changes since %s...", since_utc.isoformat())
    updated_bugs: dict[str, dict[str, Any]] = dict(existing_bugs)

    # Collect series objects
    series_objects: list[Any] = []
    for s_name in series_list:
        try:
            s_obj = ubuntu.getSeries(name_or_version=s_name)
            if s_obj:
                series_objects.append(s_obj)
        except Exception as e:
            logger.debug("Series %s could not be loaded: %s", s_name, e)

    modified_bug_objects: dict[int, Any] = {}
    bug_matched_packages: dict[int, set[str]] = {}
    bug_search_tasks: dict[int, list[Any]] = {}

    for idx, pkg_name in enumerate(packages, 1):
        # 1. Distro-level tasks modified since last run (query all statuses to detect transitions to closed)
        try:
            sp = ubuntu.getSourcePackage(name=pkg_name)
            if sp:
                tasks = sp.searchTasks(modified_since=since_utc, status=ALL_LAUNCHPAD_STATUSES)
                for task in tasks:
                    bug = task.bug
                    b_id = int(bug.id)
                    modified_bug_objects[b_id] = bug
                    bug_matched_packages.setdefault(b_id, set()).add(pkg_name)
                    bug_search_tasks.setdefault(b_id, []).append(task)
        except Exception as e:
            logger.warning("Incremental distro query failed for %s: %s", pkg_name, e)

        # 2. Active series-level tasks modified since last run
        for s_obj in series_objects:
            try:
                s_sp = s_obj.getSourcePackage(name=pkg_name)
                if s_sp:
                    tasks = s_sp.searchTasks(modified_since=since_utc, status=ALL_LAUNCHPAD_STATUSES)
                    for task in tasks:
                        bug = task.bug
                        b_id = int(bug.id)
                        modified_bug_objects[b_id] = bug
                        bug_matched_packages.setdefault(b_id, set()).add(pkg_name)
                        bug_search_tasks.setdefault(b_id, []).append(task)
            except Exception as e:
                logger.debug(
                    "Incremental series query failed for %s on %s: %s",
                    pkg_name,
                    getattr(s_obj, "name", "?"),
                    e,
                )

    logger.info("Identified %d modified bugs since %s", len(modified_bug_objects), since_utc.isoformat())

    added_count = 0
    updated_count = 0
    closed_count = 0
    pruned_count = 0

    for b_id, bug_obj in modified_bug_objects.items():
        matched_pkgs = bug_matched_packages.get(b_id, set())
        # Preserve previous package matches if existing
        if str(b_id) in updated_bugs:
            prev_pkgs = updated_bugs[str(b_id)].get("packages", [])
            matched_pkgs.update(prev_pkgs)

        b_key = str(b_id)

        # Fallback tasks: previously stored tasks, overridden by freshly modified ones
        prev_tasks = [TaskRecord.from_dict(t) for t in updated_bugs.get(b_key, {}).get("tasks", [])]
        fallback_tasks = prev_tasks + bug_search_tasks.get(b_id, [])
        try:
            record = extract_bug_record(bug_obj, matched_pkgs, fallback_tasks=fallback_tasks)
        except Exception as e:
            logger.warning("Failed to extract bug #%d; keeping previous state: %s", b_id, short_error(e))
            continue

        if record is None:
            # Bug is closed (all tasks complete) or marked as a duplicate
            if b_key in updated_bugs:
                logger.info("Bug #%d has closed or been marked as a duplicate; removing from active bugs", b_id)
                del updated_bugs[b_key]
                closed_count += 1
        else:
            # Bug is non-closed; update or add
            if b_key in updated_bugs:
                updated_count += 1
            else:
                added_count += 1
            updated_bugs[b_key] = record.to_dict()

    # Prune pass: bugs present in state but not touched by the modified-since
    # query. Launchpad's searchTasks(modified_since=...) only matches tasks on
    # the scanned packages, so bugs that were marked as duplicates or whose
    # tasks were retargeted away from the monitored packages never show up
    # there. Probe those bugs directly and drop stale ones.
    if lp is not None:
        unrefreshed_ids = sorted(int(b_id) for b_id in existing_bugs if int(b_id) not in modified_bug_objects)
        stale_bugs = prune_stale_bugs(lp, unrefreshed_ids, packages)
        for b_key in stale_bugs:
            if b_key in updated_bugs:
                del updated_bugs[b_key]
                pruned_count += 1

    logger.info(
        "Incremental update finished: %d added, %d updated, %d closed, %d pruned. Total active: %d",
        added_count,
        updated_count,
        closed_count,
        pruned_count,
        len(updated_bugs),
    )
    return updated_bugs


def prune_stale_bugs(lp: Any, bug_ids: list[int], packages: list[str]) -> list[str]:
    """Probe Launchpad for bugs that have gone stale in the state file.

    A bug is stale and should be removed from the active set if:
    - it has been marked as a duplicate of another bug,
    - it has an ignored tag (e.g. 'kernel-release-tracking-bug'), or
    - it no longer has an open Ubuntu bug task targeting one of the monitored
      source packages (e.g. its task was retargeted to an unmonitored package).

    Returns the keys (str bug ids) of stale bugs.
    """
    monitored_pkgs = {p.lower() for p in packages}
    stale_bugs: list[str] = []
    for b_id in bug_ids:
        try:
            bug = lp.load(f"/bugs/{b_id}")
        except Exception as e:
            logger.debug("Could not probe bug #%d: %s", b_id, e)
            continue

        dup_link = getattr(bug, "duplicate_of_link", None)
        if dup_link:
            logger.info("Bug #%d is marked as a duplicate of %s; removing from active bugs", b_id, dup_link)
            stale_bugs.append(str(b_id))
            continue

        bug_tags = {str(t).lower() for t in getattr(bug, "tags", [])}
        matching_ignored = bug_tags & IGNORED_TAGS
        if matching_ignored:
            logger.info(
                "Bug #%d has ignored tag (%s); removing from active bugs",
                b_id,
                ", ".join(sorted(matching_ignored)),
            )
            stale_bugs.append(str(b_id))
            continue

        try:
            task_records = [extract_task_record(t) for t in getattr(bug, "bug_tasks", []) if is_ubuntu_task(t)]
        except Exception as e:
            logger.debug("Could not inspect tasks of bug #%d: %s", b_id, e)
            continue

        open_pkgs = {pkg for t in task_records if not t.is_complete and (pkg := extract_package_name(t.target))}
        if open_pkgs & monitored_pkgs:
            continue

        logger.info(
            "Bug #%d has no open tasks on monitored packages (%s); removing from active bugs",
            b_id,
            ", ".join(sorted(monitored_pkgs)) or "none",
        )
        stale_bugs.append(str(b_id))

    return stale_bugs
