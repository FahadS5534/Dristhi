"""Attendance service: query, create, update, and delete attendance records."""

import logging
import uuid
from datetime import date, time

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestException, NotFoundException
from app.models.attendance import Attendance
from app.models.student import Student
from app.schemas.attendance import AttendanceCreate, AttendanceUpdate

logger = logging.getLogger(__name__)


async def create_attendance(
    db: AsyncSession,
    data: AttendanceCreate,
    marked_by: uuid.UUID,
    source: str = "manual",
) -> Attendance:
    """Create a single attendance record.

    Raises:
        BadRequestException: If duplicate record exists (for known students only).
    """
    # Fetch student details for denormalization
    student_name = None
    student_roll = None
    student_class = None

    if data.student_id:
        existing = await db.execute(
            select(Attendance).where(
                Attendance.student_id == data.student_id,
                Attendance.date == data.date,
                Attendance.subject == data.subject,
            )
        )
        if existing.scalar_one_or_none():
            raise BadRequestException(
                detail="Attendance already recorded for this student, date, and subject"
            )

        # Get student info
        student_row = await db.execute(select(Student).where(Student.id == data.student_id))
        student = student_row.scalar_one_or_none()
        if student:
            student_name = student.name
            student_roll = student.roll_number
            student_class = student.class_name

    record = Attendance(
        student_id=data.student_id,
        name=student_name,
        roll_number=student_roll,
        class_name=student_class,
        subject=data.subject,
        date=data.date,
        time=data.time,
        status=data.status,
        marked_by=marked_by,
        source=source,
    )
    db.add(record)
    await db.flush()
    await db.commit()
    logger.info("Created attendance for student %s on %s", data.student_id, data.date)
    return record


async def mark_attendance_auto(
    db: AsyncSession,
    student_id: uuid.UUID,
    subject: str,
    att_date: date,
    att_time: time,
    marked_by: uuid.UUID | None = None,
) -> Attendance | None:
    """Auto-mark attendance from face recognition (idempotent).

    Returns:
        The attendance record, or None if already exists.
    """
    existing = await db.execute(
        select(Attendance).where(
            Attendance.student_id == student_id,
            Attendance.date == att_date,
            Attendance.subject == subject,
        )
    )
    if existing.scalar_one_or_none():
        logger.info("Attendance already exists for %s on %s/%s", student_id, att_date, subject)
        return None

    # Fetch student for denormalization
    student_row = await db.execute(select(Student).where(Student.id == student_id))
    student = student_row.scalar_one_or_none()

    record = Attendance(
        student_id=student_id,
        name=student.name if student else None,
        roll_number=student.roll_number if student else None,
        class_name=student.class_name if student else "Unknown",
        subject=subject,
        date=att_date,
        time=att_time,
        status="present",
        marked_by=marked_by,
        source="auto",
    )
    db.add(record)
    await db.flush()
    await db.commit()
    return record


async def get_distinct_classes(db: AsyncSession) -> list[str]:
    """Return distinct non-null class_name values from the attendance table, sorted."""
    from sqlalchemy import distinct
    result = await db.execute(
        select(distinct(Attendance.class_name))
        .where(Attendance.class_name.isnot(None))
        .order_by(Attendance.class_name)
    )
    rows = result.scalars().all()
    return list(rows)


async def list_attendance(
    db: AsyncSession,
    page: int = 1,
    limit: int = 50,
    date_filter: date | None = None,
    subject_filter: str | None = None,
    student_id_filter: uuid.UUID | None = None,
    class_name_filter: str | None = None,
) -> tuple[list[dict], int]:
    """List attendance records with optional filters.

    Uses OUTER JOIN so unknown faces (NULL student_id) are also returned.
    name / roll_number / class_name come from the attendance row directly.

    Returns:
        Tuple of (attendance_dicts, total_count).
    """
    # OUTER JOIN: keeps rows where student_id IS NULL (unknown faces)
    query = (
        select(Attendance)
        .outerjoin(Student, Attendance.student_id == Student.id)
    )

    conditions = []
    if date_filter:
        conditions.append(Attendance.date == date_filter)
    if subject_filter:
        conditions.append(Attendance.subject == subject_filter)
    if student_id_filter:
        conditions.append(Attendance.student_id == student_id_filter)
    if class_name_filter:
        conditions.append(Attendance.class_name == class_name_filter)

    for cond in conditions:
        query = query.where(cond)

    # Count total (same filters)
    count_q = select(func.count()).select_from(
        select(Attendance.id).outerjoin(Student, Attendance.student_id == Student.id)
    )
    for cond in conditions:
        count_q = count_q.where(cond)
    count_q = count_q.subquery()
    total_q = select(func.count()).select_from(count_q)
    total = (await db.execute(total_q)).scalar() or 0

    # Paginate
    offset = (page - 1) * limit
    query = query.offset(offset).limit(limit).order_by(
        Attendance.class_name.asc().nullslast(),
        Attendance.date.desc(),
        Attendance.time.desc(),
    )
    result = await db.execute(query)
    rows = result.scalars().all()

    items = []
    for attendance in rows:
        item = {
            "id": attendance.id,
            "student_id": attendance.student_id,
            "name": attendance.name or "Unknown",
            "roll_number": attendance.roll_number or "UNKNOWN",
            "class_name": attendance.class_name or "Unknown",
            "subject": attendance.subject,
            "date": attendance.date,
            "time": attendance.time,
            "status": attendance.status,
            "marked_by": attendance.marked_by,
            "source": attendance.source,
            "created_at": attendance.created_at,
            "updated_at": attendance.updated_at,
        }
        items.append(item)

    return items, total


async def update_attendance(
    db: AsyncSession,
    attendance_id: uuid.UUID,
    data: AttendanceUpdate,
) -> Attendance:
    """Update any editable fields on an attendance record."""
    result = await db.execute(select(Attendance).where(Attendance.id == attendance_id))
    record = result.scalar_one_or_none()
    if record is None:
        raise NotFoundException(detail="Attendance record not found")

    record.status = data.status
    record.source = "manual"
    if data.name is not None:
        record.name = data.name
    if data.roll_number is not None:
        record.roll_number = data.roll_number
    if data.class_name is not None:
        record.class_name = data.class_name
    if data.subject is not None:
        record.subject = data.subject
    if data.date is not None:
        record.date = data.date
    if data.time is not None:
        record.time = data.time

    await db.flush()
    await db.commit()
    logger.info("Updated attendance %s", attendance_id)
    return record


async def delete_attendance(db: AsyncSession, attendance_id: uuid.UUID) -> None:
    """Delete an attendance record."""
    result = await db.execute(select(Attendance).where(Attendance.id == attendance_id))
    record = result.scalar_one_or_none()
    if record is None:
        raise NotFoundException(detail="Attendance record not found")

    await db.delete(record)
    await db.flush()
    await db.commit()
    logger.info("Deleted attendance %s", attendance_id)

