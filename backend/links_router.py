import json
import os
from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/links", tags=["links"])

LINKS_FILE = os.path.join(os.path.dirname(__file__), "links.json")


def load_links(*, can_finance: bool):
    """Use the same visible catalog for the app and assistant."""
    if not os.path.exists(LINKS_FILE):
        return {"blocks": []}
    with open(LINKS_FILE, encoding="utf-8") as f:
        data = json.load(f)
    if not can_finance:
        for block in data["blocks"]:
            # Existing installations predate the requires_finance flag.
            block["items"] = [
                item for item in block["items"]
                if not item.get("requires_finance") and "финанс" not in item["label"].casefold()
            ]
        data["blocks"] = [block for block in data["blocks"] if block["items"]]
    return data


@router.get("")
def get_links(request: Request):
    return load_links(can_finance=request.state.can_finance)
