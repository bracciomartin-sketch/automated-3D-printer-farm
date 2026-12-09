# -*- coding: utf-8 -*-
from __future__ import absolute_import

import json
import socket

import octoprint.plugin
from octoprint.events import Events
from flask import has_request_context, jsonify, request

try:
    import requests
except Exception:
    requests = None


class Error_filamentPlugin(
    octoprint.plugin.StartupPlugin,
    octoprint.plugin.TemplatePlugin,
    octoprint.plugin.AssetPlugin,
    octoprint.plugin.SettingsPlugin,
    octoprint.plugin.EventHandlerPlugin,
    octoprint.plugin.BlueprintPlugin,
):
    def __init__(self):
        self._bind_port = None

    # -------------------------
    # Settings
    # -------------------------
    def get_settings_defaults(self):
        return {
            # Per instance start value (user requested 1000g default)
            "filament_remaining_grams": 1000,

            "filament_multiplier_percent": 0.0,

            # Instance port for events (0 = use OctoPrint config port)
            "instance_port": 0,

            # Receiver
            "receiver_base_url": "http://<thedata>:8000",
            "receiver_api_key": "",
        }

    # -------------------------
    # UI
    # -------------------------
    def get_template_configs(self):
        return [dict(type="settings", custom_bindings=True)]

    def get_assets(self):
        return {
            "js": ["js/error_filament.js"],
            "css": ["css/error_filament.css"],
            "less": ["less/error_filament.less"],
        }

    # -------------------------
    # Helpers: instance ip/port
    # -------------------------
    def _capture_forwarded_port_from_request(self):
        """
        When behind a reverse proxy (octoprint_deploy/HAProxy), capture the
        external port from X-Forwarded-Port or X-Forwarded-Host.
        OctoPrint config only has the internal port (e.g. 5000).
        """
        try:
            if not has_request_context():
                return
            # X-Forwarded-Port is set by HAProxy, nginx, etc.
            port_h = request.headers.get("X-Forwarded-Port")
            if port_h:
                p = int(port_h.strip().split(",")[0].strip())
                if 1 <= p <= 65535:
                    self._last_seen_forwarded_port = p
                    return
            # Fallback: X-Forwarded-Host can be "host:port"
            host_h = request.headers.get("X-Forwarded-Host")
            if host_h:
                parts = host_h.strip().split(",")[0].strip().rsplit(":", 1)
                if len(parts) == 2:
                    p = int(parts[1])
                    if 1 <= p <= 65535:
                        self._last_seen_forwarded_port = p
        except Exception:
            pass

    def _get_octoprint_port(self):
        """
        Return the port to use when sending events.
        Priority: 1) instance_port setting, 2) X-Forwarded-Port from proxy,
        3) bind port from on_startup, 4) OctoPrint config port.
        With octoprint_deploy, config has internal port (5000) but users
        access via proxy (80/443); we use forwarded port when available.
        """
        try:
            override = self._settings.get_int(["instance_port"])
            if override and override > 0:
                return int(override)
        except Exception:
            pass
        # Use port seen from reverse proxy (octoprint_deploy/HAProxy)
        fwd = getattr(self, "_last_seen_forwarded_port", None)
        if fwd and 1 <= fwd <= 65535:
            return int(fwd)
        # Use actual bind port from OctoPrint startup
        if self._bind_port and 1 <= self._bind_port <= 65535:
            return int(self._bind_port)
        try:
            port = self._settings.global_get_int(["server", "port"])
            if port:
                return int(port)
        except Exception:
            pass
        return 0

    def _get_local_ip_best_effort(self):
        # Best-effort LAN IP for this instance
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            try:
                return socket.gethostbyname(socket.gethostname())
            except Exception:
                return "127.0.0.1"

    # -------------------------
    # Filament remaining getters/setters
    # -------------------------
    def _get_filament_remaining(self):
        try:
            v = self._settings.get_int(["filament_remaining_grams"])
            return int(v) if v is not None else 0
        except Exception:
            return 0

    def _set_filament_remaining(self, grams_int):
        grams_int = max(0, int(grams_int))
        self._settings.set_int(["filament_remaining_grams"], grams_int)
        self._settings.save()

    def _get_receiver_base_url(self):
        base_url = (self._settings.get(["receiver_base_url"]) or "").strip().rstrip("/")
        if not base_url:
            return ""
        if not (base_url.startswith("http://") or base_url.startswith("https://")):
            base_url = "http://" + base_url
        return base_url

    def _get_receiver_headers(self):
        headers = {}
        api_key = (self._settings.get(["receiver_api_key"]) or "").strip()
        if api_key:
            headers["X-API-Key"] = api_key
        return headers

    # -------------------------
    # Compute filament required for current job (grams)
    # -------------------------
    def _compute_job_filament_grams(self):
        """
        Tries to compute filament required for the current job in grams
        using OctoPrint's reported filament data only.
        Returns: int grams (rounded)
        """
        try:
            job = self._printer.get_current_job() or {}
        except Exception:
            job = {}

        filament = (job.get("filament") or {})

        # filament dict can be like {"tool0": {"volume": 12.3, "weight": 15.2}, "tool1": ...}
        total_weight_grams = 0.0
        total_volume_cm3 = 0.0

        for tool_key, tool_val in filament.items():
            if not isinstance(tool_val, dict):
                continue

            weight = tool_val.get("weight", None)
            vol = tool_val.get("volume", None)

            if isinstance(weight, (int, float)):
                total_weight_grams += float(weight)

            if isinstance(vol, (int, float)):
                total_volume_cm3 += float(vol)

        # If slicer/metadata provides direct grams, use it.
        if total_weight_grams > 0:
            return int(round(total_weight_grams))

        # Fallback: use reported volume as grams (no density/diameter required).
        if total_volume_cm3 > 0:
            return int(round(total_volume_cm3))

        # If nothing available, we can’t compute
        return 0

    # -------------------------
    # Blueprint API: GET /api/plugin/error_filament/filament
    # -------------------------
    @octoprint.plugin.BlueprintPlugin.route("/filament", methods=["GET"])
    def api_filament(self):
        self._capture_forwarded_port_from_request()
        return jsonify(filament_remaining=self._get_filament_remaining())

    @octoprint.plugin.BlueprintPlugin.route("/instance", methods=["GET"])
    def api_instance(self):
        """
        Return the IP and port used when sending events to the receiver.
        These are the values included in API requests.
        """
        self._capture_forwarded_port_from_request()
        return jsonify(
            ip=self._get_local_ip_best_effort(),
            port=int(self._get_octoprint_port()),
        )

    @octoprint.plugin.BlueprintPlugin.route("/simulate_event", methods=["POST"])
    def api_simulate_event(self):
        self._capture_forwarded_port_from_request()
        data = request.get_json(silent=True) or {}
        event_name = str(data.get("event", "")).strip().lower()
        error_reason = data.get("reason") or data.get("error")

        if event_name == "start":
            result = self._handle_print_started()
        elif event_name == "done":
            result = self._handle_print_done()
        elif event_name == "error":
            result = self._handle_print_error(error_reason=error_reason)
        elif event_name == "failed":
            result = self._handle_print_failed(error_reason=error_reason)
        else:
            return jsonify(error="Invalid event. Use 'start', 'done', 'error' or 'failed'."), 400

        if not result.get("forwarded", False):
            return jsonify(result), 502
        return jsonify(result), 200

    @octoprint.plugin.BlueprintPlugin.route("/simulate_ai_error", methods=["POST"])
    def api_simulate_ai_error(self):
        self._capture_forwarded_port_from_request()
        data = request.get_json(silent=True) or {}
        error_text = str(data.get("error") or "Spaghetti")
        try:
            error_code = int(data.get("error_code", 3))
        except Exception:
            error_code = 3

        forward = self._post_ai_error(error_text, error_code)
        response = {
            "ok": True,
            "error": error_text,
            "error_code": int(error_code),
            "forwarded": bool(forward.get("ok", False)),
            "forward_url": forward.get("url", ""),
            "forward_status_code": forward.get("status_code"),
            "forward_error": forward.get("error", ""),
        }
        if not response["forwarded"]:
            return jsonify(response), 502
        return jsonify(response), 200

    # -------------------------
    # Get job/progress data for event details
    # -------------------------
    def _get_job_details(self, filament_remaining_int, include_error_none=False):
        """
        Get job and progress data from OctoPrint for inclusion in event payload.
        Returns a dict with filament_remaining, print_time_left, print_time, percentage_done.
        If include_error_none=True, adds "error": None to details (for start/done events).
        """
        details = {
            "filament_remaining": int(filament_remaining_int),
            "print_time_left": 0,
            "print_time": 0,
            "percentage_done": 0.0,
        }
        if include_error_none:
            details["error"] = None
        try:
            data = self._printer.get_current_data() or {}
            progress = data.get("progress") or {}
            job = data.get("job") or {}

            # Progress: printTime (elapsed), printTimeLeft, completion (0-100)
            pt = progress.get("printTime")
            ptl = progress.get("printTimeLeft")
            comp = progress.get("completion")

            if pt is not None:
                details["print_time"] = int(pt)
            if ptl is not None:
                details["print_time_left"] = int(ptl)
            if comp is not None:
                details["percentage_done"] = float(comp)

            # Fallback: use job.estimatedPrintTime or lastPrintTime if progress missing
            if details["print_time"] == 0 and job:
                last_pt = job.get("lastPrintTime")
                est_pt = job.get("estimatedPrintTime")
                if last_pt is not None:
                    details["print_time"] = int(last_pt)
                elif est_pt is not None:
                    details["print_time"] = int(est_pt)
        except Exception as e:
            self._logger.warning("Could not get job details: %s", e)
        return details

    # -------------------------
    # POST to receiver
    # -------------------------
    def _post_job_status(self, event_name, filament_remaining_int, details, error=None):
        """
        POST event to /leoplugin/event.
        details: dict with filament_remaining, print_time_left, print_time, percentage_done
        error: None for start/done, or {"reason": "..."} for error/failed events
        """
        if requests is None:
            self._logger.error("Python 'requests' not available; cannot POST to receiver.")
            return {
                "ok": False,
                "url": "",
                "status_code": None,
                "error": "Python 'requests' not available",
            }

        base_url = self._get_receiver_base_url()
        if not base_url:
            self._logger.error("receiver_base_url is empty; cannot POST to receiver.")
            return {
                "ok": False,
                "url": "",
                "status_code": None,
                "error": "receiver_base_url is empty",
            }

        url = base_url + "/leoplugin/event"

        payload = {
            "ip": self._get_local_ip_best_effort(),
            "port": int(self._get_octoprint_port()),
            "event": str(event_name),
            "details": details,
            "error": error,
        }

        try:
            r = requests.post(url, json=payload, headers=self._get_receiver_headers(), timeout=5)
            if r.status_code >= 400:
                self._logger.warning(
                    "Receiver POST failed: %s %s - %s",
                    r.status_code, r.reason, (r.text or "")[:500]
                )
                return {
                    "ok": False,
                    "url": url,
                    "status_code": r.status_code,
                    "error": (r.text or r.reason or "HTTP error")[:500],
                }
            else:
                self._logger.info("Posted job status: %s payload=%s", url, json.dumps(payload))
                return {
                    "ok": True,
                    "url": url,
                    "status_code": r.status_code,
                    "error": "",
                }
        except Exception as e:
            self._logger.exception("Error posting job status to %s: %s", url, e)
            return {
                "ok": False,
                "url": url,
                "status_code": None,
                "error": str(e),
            }

    def _post_ai_error(self, error_text, error_code):
        if requests is None:
            self._logger.error("Python 'requests' not available; cannot POST AI error to receiver.")
            return {
                "ok": False,
                "url": "",
                "status_code": None,
                "error": "Python 'requests' not available",
            }

        base_url = self._get_receiver_base_url()
        if not base_url:
            self._logger.error("receiver_base_url is empty; cannot POST AI error to receiver.")
            return {
                "ok": False,
                "url": "",
                "status_code": None,
                "error": "receiver_base_url is empty",
            }

        url = base_url + "/leoplugin/ai-error"
        payload = {
            "ip": self._get_local_ip_best_effort(),
            "port": int(self._get_octoprint_port()),
            "error": str(error_text),
            "error_code": int(error_code),
        }

        try:
            r = requests.post(url, json=payload, headers=self._get_receiver_headers(), timeout=5)
            if r.status_code >= 400:
                self._logger.warning(
                    "Receiver AI error POST failed: %s %s - %s",
                    r.status_code, r.reason, (r.text or "")[:500]
                )
                return {
                    "ok": False,
                    "url": url,
                    "status_code": r.status_code,
                    "error": (r.text or r.reason or "HTTP error")[:500],
                }
            else:
                self._logger.info("Posted AI error: %s payload=%s", url, json.dumps(payload))
                return {
                    "ok": True,
                    "url": url,
                    "status_code": r.status_code,
                    "error": "",
                }
        except Exception as e:
            self._logger.exception("Error posting AI error to %s: %s", url, e)
            return {
                "ok": False,
                "url": url,
                "status_code": None,
                "error": str(e),
            }

    # -------------------------
    # Shared event logic
    # -------------------------
    def _handle_print_started(self):
        remaining = self._get_filament_remaining()
        details = self._get_job_details(remaining, include_error_none=True)
        forward = self._post_job_status("start", remaining, details, error=None)
        return {
            "event": "start",
            "filament_remaining": int(remaining),
            "forwarded": bool(forward.get("ok", False)),
            "forward_url": forward.get("url", ""),
            "forward_status_code": forward.get("status_code"),
            "forward_error": forward.get("error", ""),
        }

    def _handle_print_done(self):
        job_grams = self._compute_job_filament_grams()
        
        try:
            percent_ui = float(self._settings.get(["filament_multiplier_percent"]) or 0)
        except Exception:
            percent_ui = 0.0
            
        used_grams = job_grams + (job_grams * (percent_ui / 100.0))
        
        before = self._get_filament_remaining()
        after = max(0, before - int(round(used_grams)))

        self._logger.info(
            "PRINT_DONE: job_grams=%s percent_ui=%s used_grams=%s before=%sg after=%sg",
            job_grams, percent_ui, used_grams, before, after
        )

        self._set_filament_remaining(after)

        # Get job details (print_time, print_time_left, percentage_done) for done event
        details = self._get_job_details(after, include_error_none=True)
        # POST updated remaining with job details
        forward = self._post_job_status("done", after, details, error=None)
        return {
            "event": "done",
            "used_grams": int(round(used_grams)),
            "before": int(before),
            "after": int(after),
            "forwarded": bool(forward.get("ok", False)),
            "forward_url": forward.get("url", ""),
            "forward_status_code": forward.get("status_code"),
            "forward_error": forward.get("error", ""),
        }

    def _handle_print_error(self, error_reason=None):
        remaining = self._get_filament_remaining()
        details = self._get_job_details(remaining)
        error_obj = {"reason": str(error_reason or "Printer error")}
        forward = self._post_job_status("error", remaining, details, error=error_obj)
        return {
            "event": "error",
            "filament_remaining": int(remaining),
            "forwarded": bool(forward.get("ok", False)),
            "forward_url": forward.get("url", ""),
            "forward_status_code": forward.get("status_code"),
            "forward_error": forward.get("error", ""),
        }

    def _handle_print_failed(self, error_reason=None):
        job_grams = self._compute_job_filament_grams()
        
        try:
            percent_ui = float(self._settings.get(["filament_multiplier_percent"]) or 0)
        except Exception:
            percent_ui = 0.0

        remaining = self._get_filament_remaining()
        details = self._get_job_details(remaining)
        percentage_done = details.get("percentage_done", 0.0)

        printed_grams = job_grams * (percentage_done / 100.0)
        used_grams = printed_grams + (printed_grams * (percent_ui / 100.0))
        
        after = max(0, remaining - int(round(used_grams)))

        self._logger.info(
            "PRINT_FAILED: job_grams=%s percentage_done=%s percent_ui=%s used_grams=%s before=%sg after=%sg",
            job_grams, percentage_done, percent_ui, used_grams, remaining, after
        )

        self._set_filament_remaining(after)
        details["filament_remaining"] = after

        error_obj = {"reason": str(error_reason or "Print failed")}
        forward = self._post_job_status("failed", after, details, error=error_obj)
        return {
            "event": "failed",
            "used_grams": int(round(used_grams)),
            "before": int(remaining),
            "after": int(after),
            "filament_remaining": int(after),
            "forwarded": bool(forward.get("ok", False)),
            "forward_url": forward.get("url", ""),
            "forward_status_code": forward.get("status_code"),
            "forward_error": forward.get("error", ""),
        }

    def _extract_error_reason(self, payload):
        """Extract error reason from OctoPrint event payload."""
        if not payload or not isinstance(payload, dict):
            return None
        return payload.get("error") or payload.get("reason") or payload.get("message")

    # -------------------------
    # Events: start / done / failed / error
    # -------------------------
    def on_event(self, event, payload):
        if event == Events.PRINT_STARTED:
            self._handle_print_started()
            return

        if event == Events.PRINT_DONE:
            self._handle_print_done()
            return

        if event == Events.PRINT_FAILED:
            self._handle_print_failed(error_reason=self._extract_error_reason(payload))
            return

        events_error = getattr(Events, "ERROR", None)
        if events_error and event == events_error:
            self._handle_print_error(error_reason=self._extract_error_reason(payload))
            return

    # -------------------------
    # Startup
    # -------------------------
    def on_startup(self, host, port):
        """Capture actual bind port from OctoPrint server startup."""
        self._bind_port = int(port)
        self._logger.info("Instance port=%s (from on_startup)", self._bind_port)

    def on_after_startup(self):
        self._last_seen_forwarded_port = None  # From X-Forwarded-Port when behind proxy
        self._logger.info("Error_filament plugin loaded (filament endpoint + start/done POST).")

    # -------------------------
    # Software update hook (unchanged)
    # -------------------------
    def get_update_information(self):
        return {
            "error_filament": {
                "displayName": "Error_filament Plugin",
                "displayVersion": self._plugin_version,
                "type": "github_release",
                "user": "you",
                "repo": "OctoPrint-Error_filament",
                "current": self._plugin_version,
                "pip": "https://github.com/you/OctoPrint-Error_filament/archive/{target_version}.zip",
            }
        }


__plugin_name__ = "Error_filament Plugin"
__plugin_pythoncompat__ = ">=3,<4"


def __plugin_load__():
    global __plugin_implementation__
    __plugin_implementation__ = Error_filamentPlugin()

    global __plugin_hooks__
    __plugin_hooks__ = {
        "octoprint.plugin.softwareupdate.check_config": __plugin_implementation__.get_update_information
    }
