import json
from datetime import datetime
from typing import Union, Optional


# Function that will print a json object with indent

def print_json_with_indent(json_object):
    print(json.dumps(json_object, indent=4))


def format_datetime_dd_mm_yy_hh_mm(dt: Union[datetime, str, None]) -> str:
    """
    Format datetime as dd/mm/yy hh:mm (no seconds).
    Accepts datetime, ISO string, or None.
    """
    if dt is None:
        return ""
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return str(dt)
    return dt.strftime("%d/%m/%y %H:%M")
    
