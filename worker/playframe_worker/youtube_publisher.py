from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import requests


YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
YOUTUBE_API_URL = "https://www.googleapis.com/youtube/v3"
CHUNK_BYTES = 8 * 1024 * 1024  # Multiple of Google's 256 KiB resumable-upload granularity.


class YouTubeUploadError(RuntimeError):
    pass


def _json_response(response: requests.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise YouTubeUploadError(
            f"YouTube returned non-JSON HTTP {response.status_code}"
        ) from exc
    if not isinstance(payload, dict):
        raise YouTubeUploadError("YouTube returned an unexpected response")
    return payload


def _next_offset(response: requests.Response) -> int:
    value = response.headers.get("Range", "")
    if not value:
        return 0
    try:
        return int(value.rsplit("-", 1)[1]) + 1
    except (ValueError, IndexError):
        raise YouTubeUploadError("YouTube returned an invalid resumable-upload range")


def _query_upload_session(
    session: requests.Session,
    session_url: str,
    access_token: str,
    total_size: int,
    timeout: int,
) -> tuple[int | None, dict[str, Any] | None]:
    response = session.put(
        session_url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Length": "0",
            "Content-Range": f"bytes */{total_size}",
        },
        data=b"",
        timeout=timeout,
    )
    if response.status_code in (200, 201):
        return None, _json_response(response)
    if response.status_code == 308:
        return _next_offset(response), None
    if response.status_code in (404, 410):
        return -1, None
    detail = response.text[:500]
    raise YouTubeUploadError(
        f"YouTube upload-session check failed (HTTP {response.status_code}): {detail}"
    )


def _start_session(
    session: requests.Session,
    access_token: str,
    total_size: int,
    metadata: dict[str, Any],
    timeout: int,
) -> str:
    response = session.post(
        YOUTUBE_UPLOAD_URL,
        params={"uploadType": "resumable", "part": "snippet,status"},
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "video/mp4",
            "X-Upload-Content-Length": str(total_size),
        },
        json=metadata,
        timeout=timeout,
    )
    if response.status_code not in (200, 201):
        raise YouTubeUploadError(
            f"YouTube could not initialize the upload (HTTP {response.status_code}): "
            f"{response.text[:700]}"
        )
    location = response.headers.get("Location")
    if not location or not location.startswith("https://"):
        raise YouTubeUploadError("YouTube did not return a secure resumable upload URL")
    return location


def upload_video_resumable(
    *,
    file_path: Path,
    access_token: str,
    metadata: dict[str, Any],
    session_url: str | None = None,
    on_session: Callable[[str], None] | None = None,
    on_progress: Callable[[int, str], None] | None = None,
    session: requests.Session | None = None,
    timeout: int = 180,
) -> dict[str, Any]:
    """Upload a verified MP4 using YouTube's resumable protocol.

    The caller persists the returned session URL through on_session before
    sending media bytes. On worker restart, the persisted URL is queried and
    resumed rather than starting a duplicate video upload.
    """
    path = Path(file_path)
    if not path.is_file():
        raise YouTubeUploadError("The verified shared-output MP4 is missing")
    total_size = path.stat().st_size
    if total_size <= 0:
        raise YouTubeUploadError("The YouTube upload file is empty")
    client = session or requests.Session()
    active_url = session_url or _start_session(
        client, access_token, total_size, metadata, timeout
    )
    if on_session:
        on_session(active_url)

    offset = 0
    if session_url:
        offset, completed = _query_upload_session(
            client, active_url, access_token, total_size, timeout
        )
        if completed is not None:
            return completed
        if offset == -1:
            active_url = _start_session(
                client, access_token, total_size, metadata, timeout
            )
            if on_session:
                on_session(active_url)
            offset = 0

    with path.open("rb") as handle:
        while offset < total_size:
            handle.seek(offset)
            chunk = handle.read(min(CHUNK_BYTES, total_size - offset))
            if not chunk:
                raise YouTubeUploadError("Could not read the next upload chunk")
            end = offset + len(chunk) - 1
            response = client.put(
                active_url,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {offset}-{end}/{total_size}",
                },
                data=chunk,
                timeout=timeout,
            )
            if response.status_code in (200, 201):
                result = _json_response(response)
                if not result.get("id"):
                    raise YouTubeUploadError("YouTube completed the upload without returning a video ID")
                if on_progress:
                    on_progress(100, "Video uploaded; YouTube is processing it")
                return result
            if response.status_code == 308:
                next_offset = _next_offset(response)
                if next_offset <= offset:
                    raise YouTubeUploadError("YouTube did not advance the resumable upload")
                offset = next_offset
                if on_progress:
                    on_progress(
                        min(99, int((offset / total_size) * 100)),
                        f"Uploading to YouTube ({int((offset / total_size) * 100)}%)",
                    )
                continue
            if response.status_code in (401, 403):
                raise YouTubeUploadError(
                    f"YouTube rejected the upload (HTTP {response.status_code}): {response.text[:700]}"
                )
            raise YouTubeUploadError(
                f"YouTube upload failed (HTTP {response.status_code}): {response.text[:700]}"
            )

    raise YouTubeUploadError("YouTube upload ended before returning a video ID")


def get_video_processing_status(
    access_token: str,
    video_id: str,
    session: requests.Session | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    client = session or requests.Session()
    response = client.get(
        f"{YOUTUBE_API_URL}/videos",
        params={"part": "processingDetails,status", "id": video_id},
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=timeout,
    )
    if response.status_code != 200:
        raise YouTubeUploadError(
            f"YouTube processing status check failed (HTTP {response.status_code}): "
            f"{response.text[:600]}"
        )
    payload = _json_response(response)
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise YouTubeUploadError("YouTube no longer returns the uploaded video")
    item = items[0]
    processing = item.get("processingDetails") or {}
    status = item.get("status") or {}
    return {
        "processing_status": str(processing.get("processingStatus") or "processing"),
        "privacy_status": str(status.get("privacyStatus") or ""),
        "upload_status": str(status.get("uploadStatus") or ""),
    }
