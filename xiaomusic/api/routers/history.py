"""播放历史接口"""

import logging

from fastapi import APIRouter, Query, Request

from xiaomusic import play_history

router = APIRouter()
log = logging.getLogger("xiaomusic")


@router.get("/api/history")
async def api_get_history(limit: int = Query(50, ge=1, le=200)):
    try:
        data = play_history.get_history(limit)
        return {"success": True, "data": data, "total": len(data)}
    except Exception as e:
        log.warning("get play history failed: %s", e)
        return {"success": False, "error": str(e), "data": []}


@router.post("/api/history/add")
async def api_add_history(request: Request):
    try:
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        item = play_history.record(body)
        return {"success": True, "item": item}
    except Exception as e:
        log.warning("add play history failed: %s", e)
        return {"success": False, "error": str(e)}


@router.post("/api/history/clear")
async def api_clear_history():
    try:
        play_history.clear()
        return {"success": True}
    except Exception as e:
        log.warning("clear play history failed: %s", e)
        return {"success": False, "error": str(e)}