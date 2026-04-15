"""Face matching and embedding comparison using cosine similarity."""

import logging

import numpy as np
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import embedding_cache
from app.core.config import settings
from app.models.student import Embedding

logger = logging.getLogger(__name__)


def cosine_similarity(embedding_a: np.ndarray, embedding_b: np.ndarray) -> float:
    """Compute cosine similarity between two embeddings.

    Both embeddings should be L2-normalized for accurate results.

    Args:
        embedding_a: First 512-dim embedding.
        embedding_b: Second 512-dim embedding.

    Returns:
        Cosine similarity score in range [-1, 1].
    """
    return float(np.dot(embedding_a, embedding_b))


def l2_normalize(embedding: np.ndarray) -> np.ndarray:
    """L2-normalize an embedding vector.

    Args:
        embedding: Input embedding array.

    Returns:
        L2-normalized embedding.
    """
    norm = np.linalg.norm(embedding)
    if norm > 0:
        return embedding / norm
    return embedding


async def find_best_match(
    db: AsyncSession,
    query_embedding: np.ndarray,
    threshold: float | None = None,
) -> tuple[str | None, float]:
    """Find the best matching student for a given face embedding.

    Uses pgvector's cosine distance operator for efficient similarity search.

    Args:
        db: Async database session.
        query_embedding: L2-normalized 512-dim query embedding.
        threshold: Minimum cosine similarity threshold (default from settings).

    Returns:
        Tuple of (student_id or None, similarity_score).
    """
    if threshold is None:
        threshold = settings.COSINE_SIMILARITY_THRESHOLD

    # L2-normalize before comparison
    query_embedding = l2_normalize(query_embedding)
    embedding_list = query_embedding.tolist()

    # Use pgvector cosine distance operator (<=>)
    # cosine_distance = 1 - cosine_similarity
    # So we convert: similarity = 1 - distance
    query = text("""
        SELECT 
            e.student_id,
            1 - (e.embedding <=> CAST(:query_embedding AS vector)) AS similarity
        FROM embeddings e
        JOIN students s ON e.student_id = s.id AND s.is_active = true
        ORDER BY e.embedding <=> CAST(:query_embedding AS vector) ASC
        LIMIT 1
    """)

    result = await db.execute(
        query,
        {"query_embedding": str(embedding_list)},
    )
    row = result.first()

    if row is None:
        logger.info("No embeddings in database for comparison")
        return None, 0.0

    student_id, similarity = str(row[0]), float(row[1])
    logger.info(
        "Best match: student_id=%s, similarity=%.4f (threshold=%.2f)",
        student_id,
        similarity,
        threshold,
    )

    if similarity >= threshold:
        return student_id, similarity
    return None, similarity


async def find_matches_batch(
    db: AsyncSession,
    query_embeddings: list[np.ndarray],
    threshold: float | None = None,
) -> list[tuple[str | None, float]]:
    """Find best matches for a batch of face embeddings.

    Args:
        db: Async database session.
        query_embeddings: List of L2-normalized 512-dim embeddings.
        threshold: Minimum cosine similarity threshold.

    Returns:
        List of (student_id or None, similarity_score) tuples.
    """
    results: list[tuple[str | None, float]] = []
    for embedding in query_embeddings:
        match = await find_best_match(db, embedding, threshold)
        results.append(match)
    return results
