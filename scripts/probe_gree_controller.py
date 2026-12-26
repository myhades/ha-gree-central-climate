#!/usr/bin/env python3
"""Read-only protocol probe for a Gree central air-conditioning gateway."""

from __future__ import annotations

import argparse
import base64
import copy
import importlib.util
import json
import socket
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_repo_module(name: str, relative_path: str) -> Any:
    """Load a module without importing the HA custom-component package."""
    path = REPO_ROOT / relative_path
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


try:
    _ciper = _load_repo_module(
        "gree_probe_ciper", "custom_components/gree_central/ciper.py"
    )
    _utils = _load_repo_module(
        "gree_probe_utils", "custom_components/gree_central/utils.py"
    )
except ModuleNotFoundError as err:
    if err.name == "cryptography":
        raise SystemExit(
            "Missing dependency: install cryptography with "
            "'python -m pip install cryptography'."
        ) from err
    raise

CIPER_KEY: str = _ciper.CIPER_KEY
ciper_decrypt = _ciper.ciperDecrypt
ciper_encrypt = _ciper.ciperEncrypt
extract_json_messages = _utils.extract_json_messages

DEFAULT_PORT = 7000
DEFAULT_HOST = "192.168.50.172"

# Exactly the fields currently requested by bridge.py.
INTEGRATION_STATUS_FIELDS = [
    "Pow",
    "Mod",
    "SetTem",
    "WdSpd",
    "Air",
    "Blo",
    "Health",
    "SwhSlp",
    "SwingLfRig",
    "Quiet",
    "SvSt",
    "Add0.1",
]

# Read-only status names seen in related Gree protocols and firmware families.
# Unknown names are normally echoed, ignored, or returned with a sentinel value.
CANDIDATE_STATUS_FIELDS = [
    "TemUn",
    "SwUpDn",
    "SwingUpDown",
    "Lig",
    "Light",
    "Tur",
    "StHt",
    "HeatCoolType",
    "TemRec",
    "SetTemRec",
    "SlpMod",
    "Dry",
    "FanAuto",
    "IFeel",
    "Eco",
    "Energysaving",
    "AntiDirectBlow",
    "DwatSen",
    "InTem",
    "OutTem",
    "EnvTem",
    "Err",
    "Fault",
    "RunTime",
    "Elec",
    "Pwr",
    "AcSvSt",
    "Add0.5",
]

KNOWN_CONTROLLER_FIELDS = {
    "t",
    "mac",
    "brand",
    "model",
    "mid",
    "ver",
    "catalog",
    "subCnt",
}
KNOWN_SUBDEVICE_FIELDS = {
    "mac",
    "brand",
    "model",
    "mid",
    "ver",
    "catalog",
}

# These mirror the value assumptions currently made by climate.py.
INTEGRATION_VALUE_RANGES = {
    "Pow": set(range(2)),
    "Mod": set(range(5)),
    "WdSpd": set(range(7)),
    "SwhSlp": set(range(2)),
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _chunks(values: list[str], size: int) -> Iterable[list[str]]:
    for index in range(0, len(values), size):
        yield values[index : index + size]


def _redact_key(key: str | None) -> str | None:
    if not key:
        return None
    return f"{key[:4]}...{key[-4:]} ({len(key)} chars)"


def _sanitize_decoded_payload(payload: Any) -> Any:
    """Remove the negotiated AES key while preserving response structure."""
    sanitized = copy.deepcopy(payload)
    if isinstance(sanitized, dict) and sanitized.get("t") == "bindOk":
        key = sanitized.get("key")
        if isinstance(key, str):
            sanitized["key"] = _redact_key(key)
    return sanitized


class GreeReadOnlyProbe:
    """Perform discovery and read-only packed requests against one gateway."""

    def __init__(
        self,
        host: str,
        port: int,
        timeout: float,
        verbose: bool,
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.verbose = verbose
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", 0))
        self.sock.settimeout(min(0.2, timeout))

        self.controller: dict[str, Any] | None = None
        self.session_key: str | None = None
        self.subdevices: dict[str, dict[str, Any]] = {}
        self.transcript: list[dict[str, Any]] = []
        self.status_samples: list[dict[str, Any]] = []
        self.warnings: list[str] = []

    def close(self) -> None:
        self.sock.close()

    def _log(self, text: str) -> None:
        if self.verbose:
            print(text, flush=True)

    def _record_outbound(self, label: str, payload: dict[str, Any]) -> None:
        stored = dict(payload)
        if stored.get("t") == "pack":
            stored["pack"] = "<encrypted; see decoded_request>"
        self.transcript.append(
            {
                "time": _utc_now(),
                "direction": "out",
                "label": label,
                "address": f"{self.host}:{self.port}",
                "payload": stored,
            }
        )

    def _send(self, payload: dict[str, Any], label: str) -> None:
        wire = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self._record_outbound(label, payload)
        self._log(f"-> {label}: {len(wire)} bytes")
        self.sock.sendto(wire, (self.host, self.port))

    def _decode_payload(
        self, payload: Any
    ) -> tuple[Any, list[dict[str, Any]]]:
        layers: list[dict[str, Any]] = []
        current = payload
        for _ in range(4):
            if not isinstance(current, dict) or current.get("t") != "pack":
                break
            encrypted = current.get("pack")
            if not isinstance(encrypted, str):
                layers.append({"error": "pack is not a string"})
                break

            decoded = None
            errors: list[str] = []
            keys = _unique(
                key for key in (self.session_key, CIPER_KEY) if isinstance(key, str)
            )
            for key in keys:
                try:
                    plaintext = ciper_decrypt(encrypted, key)
                    decoded = json.loads(plaintext)
                    layers.append(
                        {
                            "envelope": {k: v for k, v in current.items() if k != "pack"},
                            "key_used": "session" if key == self.session_key else "default",
                            "plaintext": plaintext,
                        }
                    )
                    break
                except Exception as err:  # Keep all failed-key evidence in the report.
                    errors.append(f"{type(err).__name__}: {err}")
            if decoded is None:
                layers.append({"errors": errors})
                break
            current = decoded
        return current, layers

    def _consume(self, raw: str, address: tuple[str, int]) -> list[dict[str, Any]]:
        messages, remainder = extract_json_messages(raw)
        decoded_messages: list[dict[str, Any]] = []
        if remainder:
            self.warnings.append(
                f"Incomplete JSON from {address[0]}:{address[1]}: {remainder[:120]!r}"
            )

        for message in messages:
            try:
                parsed = json.loads(message)
            except json.JSONDecodeError as err:
                self.warnings.append(f"Invalid JSON from {address[0]}: {err}")
                continue
            decoded, layers = self._decode_payload(parsed)
            stored_layers = copy.deepcopy(layers)
            if isinstance(decoded, dict) and decoded.get("t") == "bindOk":
                for layer in stored_layers:
                    if "plaintext" in layer:
                        layer["plaintext"] = "<redacted bindOk payload>"
            entry = {
                "time": _utc_now(),
                "direction": "in",
                "address": f"{address[0]}:{address[1]}",
                "raw": message,
                "parsed": parsed,
                "decoded": _sanitize_decoded_payload(decoded),
                "decode_layers": stored_layers,
            }
            self.transcript.append(entry)
            if isinstance(decoded, dict):
                decoded_messages.append(decoded)
                command = decoded.get("t")
                self._log(f"<- {command or '?'} from {address[0]}:{address[1]}")
                from_target = address[0] == self.host
                if command == "dev" and from_target:
                    self.controller = decoded
                elif (
                    command == "bindOk"
                    and from_target
                    and isinstance(decoded.get("key"), str)
                ):
                    self.session_key = decoded["key"]
                elif command == "subList" and from_target:
                    for item in decoded.get("list", []):
                        if isinstance(item, dict) and item.get("mac"):
                            self.subdevices[str(item["mac"]).lower()] = item
                elif command in {"dat", "res"} and from_target:
                    self.status_samples.append(decoded)
        return decoded_messages

    def _collect(self, duration: float | None = None) -> list[dict[str, Any]]:
        deadline = time.monotonic() + (self.timeout if duration is None else duration)
        found: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            try:
                data, address = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError as err:
                self.warnings.append(f"UDP receive failed: {err}")
                break
            found.extend(self._consume(data.decode("utf-8", errors="replace"), address))
        return found

    def _packed_payload(
        self, message: dict[str, Any], index: int = 0
    ) -> dict[str, Any]:
        if self.controller is None:
            raise RuntimeError("Controller must be discovered before packed requests")
        key = self.session_key or CIPER_KEY
        return {
            "cid": "app",
            "t": "pack",
            "uid": 0,
            "i": index,
            "pack": ciper_encrypt(message, key),
            "tcid": self.controller["mac"],
        }

    def _send_packed(
        self,
        message: dict[str, Any],
        label: str,
        index: int = 0,
    ) -> list[dict[str, Any]]:
        payload = self._packed_payload(message, index=index)
        self._send(payload, label)
        self.transcript[-1]["decoded_request"] = message
        self.transcript[-1]["key_used"] = (
            "session" if self.session_key else "default"
        )
        return self._collect()

    def discover(self, attempts: int) -> bool:
        for attempt in range(1, attempts + 1):
            self._send({"t": "scan"}, f"scan #{attempt}")
            self._collect()
            if self.controller is not None:
                return True
        return False

    def bind(self, attempts: int) -> bool:
        assert self.controller is not None
        request = {"mac": self.controller["mac"], "t": "bind", "uid": 0}
        for attempt in range(1, attempts + 1):
            messages = self._send_packed(request, f"bind #{attempt}", index=1)
            if any(message.get("t") == "bindOk" for message in messages):
                return self.session_key is not None
        return False

    def load_subdevices(self, max_pages: int) -> None:
        assert self.controller is not None
        expected = _as_int(self.controller.get("subCnt"))
        empty_pages = 0
        for index in range(max_pages):
            before = len(self.subdevices)
            request = {"t": "subDev", "mac": self.controller["mac"], "i": index}
            messages = self._send_packed(request, f"subdevice page {index}")
            got_sublist = any(message.get("t") == "subList" for message in messages)
            if len(self.subdevices) == before:
                empty_pages += 1
            else:
                empty_pages = 0
            if expected and len(self.subdevices) >= expected:
                break
            if got_sublist and empty_pages >= 2:
                break

    def query_status(
        self,
        fields: list[str],
        samples: int,
        candidate_chunk_size: int,
        deep: bool,
    ) -> None:
        for mac in self.subdevices:
            for sample in range(1, samples + 1):
                request = {"cols": fields, "mac": mac, "t": "status"}
                self._send_packed(request, f"standard status {mac} #{sample}")

            candidates = CANDIDATE_STATUS_FIELDS
            groups = ([field] for field in candidates) if deep else _chunks(
                candidates, candidate_chunk_size
            )
            for group_number, candidate_group in enumerate(groups, start=1):
                requested = _unique(["Pow", *candidate_group])
                request = {"cols": requested, "mac": mac, "t": "status"}
                self._send_packed(
                    request, f"candidate status {mac} group {group_number}"
                )

    def build_report(self) -> dict[str, Any]:
        controller_extra: dict[str, Any] = {}
        if self.controller:
            controller_extra = {
                key: value
                for key, value in self.controller.items()
                if key not in KNOWN_CONTROLLER_FIELDS
            }

        subdevice_extra = {
            mac: {
                key: value
                for key, value in item.items()
                if key not in KNOWN_SUBDEVICE_FIELDS
            }
            for mac, item in self.subdevices.items()
        }

        observed: dict[str, dict[str, list[Any]]] = {}
        shape_errors: list[str] = []
        for sample in self.status_samples:
            mac = str(sample.get("mac", "unknown")).lower()
            field_key, value_key = (
                ("cols", "dat") if sample.get("t") == "dat" else ("opt", "val")
            )
            fields = sample.get(field_key, [])
            values = sample.get(value_key, [])
            if not isinstance(fields, list) or not isinstance(values, list):
                shape_errors.append(f"{mac}: {field_key}/{value_key} is not a list")
                continue
            if len(fields) != len(values):
                shape_errors.append(
                    f"{mac}: {len(fields)} {field_key} but {len(values)} {value_key}"
                )
            bucket = observed.setdefault(mac, {})
            for field, value in zip(fields, values):
                values_seen = bucket.setdefault(str(field), [])
                if value not in values_seen:
                    values_seen.append(value)

        nonempty_extra_status = {
            mac: {
                field: values
                for field, values in fields.items()
                if field not in INTEGRATION_STATUS_FIELDS
                and any(value != "" and value is not None for value in values)
            }
            for mac, fields in observed.items()
        }
        nonempty_extra_status = {
            mac: fields for mac, fields in nonempty_extra_status.items() if fields
        }
        empty_echoes = sorted(
            {
                field
                for fields in observed.values()
                for field, values in fields.items()
                if field not in INTEGRATION_STATUS_FIELDS
                and values
                and all(value == "" or value is None for value in values)
            }
        )

        expected = _as_int((self.controller or {}).get("subCnt"))
        findings: list[str] = []
        assumption_issues: list[str] = []
        for mac, fields in observed.items():
            missing = [
                field for field in INTEGRATION_STATUS_FIELDS if field not in fields
            ]
            if missing:
                assumption_issues.append(
                    f"{mac}: integration status response omitted {', '.join(missing)}"
                )
            for field, allowed in INTEGRATION_VALUE_RANGES.items():
                for value in fields.get(field, []):
                    if isinstance(value, int) and value not in allowed:
                        assumption_issues.append(
                            f"{mac}: {field}={value} is outside the values handled "
                            f"by the integration ({min(allowed)}..{max(allowed)})"
                        )
        if expected != len(self.subdevices):
            findings.append(
                f"Controller reports subCnt={expected}, but {len(self.subdevices)} "
                "unique subdevices were discovered."
            )
        if controller_extra:
            findings.append(
                "Controller discovery contains fields not mapped by the integration: "
                + ", ".join(sorted(controller_extra))
            )
        extra_sub_fields = sorted(
            {field for fields in subdevice_extra.values() for field in fields}
        )
        if extra_sub_fields:
            findings.append(
                "Subdevice records contain fields not mapped by the integration: "
                + ", ".join(extra_sub_fields)
            )
        extra_option_fields = sorted(
            {field for fields in nonempty_extra_status.values() for field in fields}
        )
        if extra_option_fields:
            findings.append(
                "Candidate status fields returned non-empty values: "
                + ", ".join(extra_option_fields)
            )
        if empty_echoes:
            findings.append(
                "Candidate fields echoed only empty values and are probably unsupported: "
                + ", ".join(empty_echoes)
            )
        findings.extend(shape_errors)
        findings.extend(assumption_issues)
        if not self.status_samples:
            findings.append("No dat/res status response was received.")

        return {
            "probe": {
                "created_at": _utc_now(),
                "target": f"{self.host}:{self.port}",
                "local_address": f"{self.sock.getsockname()[0]}:{self.sock.getsockname()[1]}",
                "read_only_commands": ["scan", "bind", "subDev", "status"],
                "session_key_redacted": _redact_key(self.session_key),
            },
            "controller": self.controller,
            "controller_unmapped_fields": controller_extra,
            "subdevices": list(self.subdevices.values()),
            "subdevice_unmapped_fields": subdevice_extra,
            "observed_status": observed,
            "candidate_status_fields_with_values": nonempty_extra_status,
            "candidate_status_fields_empty_or_unsupported": empty_echoes,
            "integration_assumption_issues": assumption_issues,
            "findings": findings,
            "warnings": _unique(self.warnings),
            "transcript": self.transcript,
        }


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _default_output(host: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return Path(f"gree_probe_{host.replace('.', '_')}_{stamp}.json")


def _write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )


def _print_summary(report: dict[str, Any], output: Path | None) -> None:
    controller = report.get("controller") or {}
    print("\nGree read-only probe complete")
    print(f"Target:      {report['probe']['target']}")
    print(
        "Controller:  "
        f"{controller.get('mac', 'not discovered')} "
        f"model={controller.get('model', '?')} firmware={controller.get('ver', '?')}"
    )
    print(f"Subdevices:  {len(report['subdevices'])}")
    print(f"Status MACs: {len(report['observed_status'])}")
    extra_fields = sorted(
        {
            field
            for fields in report["candidate_status_fields_with_values"].values()
            for field in fields
        }
    )
    print(
        "Candidate fields with values: "
        f"{', '.join(extra_fields) if extra_fields else 'none observed'}"
    )
    for finding in report["findings"]:
        print(f"Finding:     {finding}")
    for warning in report["warnings"]:
        print(f"Warning:     {warning}")
    if output is not None:
        print(f"Report:      {output.resolve()}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Discover, bind and inspect a Gree central AC gateway using only "
            "read-only protocol requests."
        )
    )
    parser.add_argument("host", nargs="?", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--timeout", type=float, default=2.5)
    parser.add_argument("--attempts", type=int, default=2)
    parser.add_argument("--samples", type=int, default=2)
    parser.add_argument("--max-pages", type=int, default=16)
    parser.add_argument("--candidate-chunk-size", type=int, default=8)
    parser.add_argument(
        "--deep",
        action="store_true",
        help="Probe candidate status names one at a time (slower, more conclusive).",
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--no-output", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.timeout <= 0 or args.attempts <= 0 or args.samples <= 0:
        raise SystemExit("--timeout, --attempts and --samples must be positive")
    if args.max_pages <= 0 or args.candidate_chunk_size <= 0:
        raise SystemExit("--max-pages and --candidate-chunk-size must be positive")

    output = None if args.no_output else (args.output or _default_output(args.host))
    probe = GreeReadOnlyProbe(args.host, args.port, args.timeout, args.verbose)
    exit_code = 0
    try:
        if not probe.discover(args.attempts):
            probe.warnings.append("Controller did not answer the scan request.")
            exit_code = 2
        elif not probe.bind(args.attempts):
            probe.warnings.append("Controller was discovered but bindOk was not received.")
            exit_code = 3
        else:
            probe.load_subdevices(args.max_pages)
            if probe.subdevices:
                probe.query_status(
                    INTEGRATION_STATUS_FIELDS,
                    args.samples,
                    args.candidate_chunk_size,
                    args.deep,
                )
            else:
                probe.warnings.append("No subdevices were returned by subDev requests.")
                exit_code = 4
        report = probe.build_report()
        if output is not None:
            _write_report(output, report)
        _print_summary(report, output)
    except (OSError, ValueError, KeyError, json.JSONDecodeError, base64.binascii.Error) as err:
        probe.warnings.append(f"Probe failed: {type(err).__name__}: {err}")
        report = probe.build_report()
        if output is not None:
            _write_report(output, report)
        _print_summary(report, output)
        exit_code = 1
    finally:
        probe.close()
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
