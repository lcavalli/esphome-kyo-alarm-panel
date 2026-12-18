from pathlib import Path
import re
import subprocess

from esphome import automation
import esphome.codegen as cg
from esphome.components import time, uart
import esphome.config_validation as cv
from esphome.const import CONF_ID, CONF_MODEL, CONF_TIME_ID, CONF_UART_ID
import esphome.final_validate as fv

CODEOWNERS = ["@lcavalli"]
DEPENDENCIES = ["uart"]
MULTI_CONF = True

CONF_CLOCK_MAX_DRIFT = "clock_max_drift"
CONF_IDLE_TIMEOUT = "idle_timeout"
CONF_KYO_ALARM_ID = "kyo_alarm_id"
CONF_LANGUAGE = "language"
CONF_ON_EVENT = "on_event"
CONF_PASSTHROUGH = "passthrough"
CONF_REQUEST = "request"
CONF_ZONE = "zone"
CONF_ZONES = "zones"

kyo_alarm_ns = cg.esphome_ns.namespace("kyo_alarm")
KyoAlarmComponent = kyo_alarm_ns.class_(
    "KyoAlarmComponent", cg.PollingComponent, uart.UARTDevice
)
KyoAlarmListener = kyo_alarm_ns.class_("KyoAlarmListener")
KyoPassthroughPort = kyo_alarm_ns.class_("KyoPassthroughPort", uart.UARTComponent)
StatusField = kyo_alarm_ns.enum("StatusField", is_class=True)
ReadRawAction = kyo_alarm_ns.class_("ReadRawAction", automation.Action)
KyoEvent = kyo_alarm_ns.struct("KyoEvent")
KyoEventConstRef = KyoEvent.operator("ref").operator("const")

# Supported models and their number of zones
MODELS = {
    "KYO32G": 32,
}
MAX_ZONES = max(MODELS.values())

# Languages of the event descriptions
LANGUAGES = ["en", "it"]


def enable_event_log():
    """Compile in the event log, used by the last_event text sensor and the on_event automations."""
    cg.add_define("USE_KYO_ALARM_EVENT_LOG")


# A line of .git/FETCH_HEAD: "<sha>\t[not-for-merge]\t[tag |branch ]'<name>' of <url>", without a kind for a commit
# or another ref, e.g. refs/pull/1/head
FETCH_HEAD_LINE = re.compile(r"[^\t]*\t[^\t]*\t(?:(tag|branch) )?'([^']*)' of ")


def _git(path, *args):
    """The output of a git command run in `path`, None if it fails (git missing, not a repository, ...)."""
    try:
        result = subprocess.run(
            ["git", "-C", str(path), *args],
            capture_output=True,
            encoding="utf-8",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def component_version(path):
    """The release of the component in `path` the firmware is built from: the tag of the external_components source
    (github://lcavalli/esphome-kyo-alarm-panel@v1.3.0 -> "v1.3.0"), otherwise "<branch>@<commit>", or the commit
    alone when the branch is unknown. "-dirty" is added when tracked files were changed, "unknown" without git.
    """
    info = _git(
        path,
        "rev-parse",
        "--is-shallow-repository",
        "--absolute-git-dir",
        "--short",
        "HEAD",
    )
    if info is None:
        return "unknown"
    shallow, git_dir, commit = info.splitlines()
    # --no-optional-locks: do not refresh the index of a checkout that may be in use
    changed = _git(
        path, "--no-optional-locks", "status", "--porcelain", "--untracked-files=no"
    )
    dirty = "-dirty" if changed else ""

    fetch_head = Path(git_dir) / "FETCH_HEAD"
    if shallow == "true" and fetch_head.is_file():
        # Cloned by external_components with a ref (or refreshed): `git clone --depth=1`, then
        # `git fetch --depth=1 origin <ref>` and `git reset --hard FETCH_HEAD`. That does not create the tag locally,
        # its name is only in FETCH_HEAD, and the local branch stays the default one whatever the ref
        if _git(path, "rev-parse", "--short", "FETCH_HEAD^{commit}") != commit:
            # Moved since the fetch (e.g. ESPHome restored the previous commit after a failed update)
            return commit + dirty
        match = FETCH_HEAD_LINE.match(fetch_head.read_text(encoding="utf-8"))
        kind, ref = match.groups() if match else (None, None)
        if kind == "tag":
            return ref + dirty
        if kind != "branch":
            ref = None
    else:
        # A full checkout (a local source), or a clone of the default branch: None when detached
        ref = _git(path, "symbolic-ref", "--short", "-q", "HEAD")

    if tag := _git(path, "describe", "--tags", "--exact-match", "HEAD"):
        return tag + dirty
    return f"{ref}@{commit}{dirty}" if ref else commit + dirty


def validate_unique_zones(zones):
    seen = set()
    for zone in zones:
        number = zone[CONF_ZONE]
        if number in seen:
            raise cv.Invalid(f"Zone {number} is configured more than once")
        seen.add(number)
    return zones


def zones_schema(entities):
    """A list of zones, each with the optional `entities` (key -> entity schema)."""
    return cv.All(
        cv.ensure_list(
            cv.Schema(
                {
                    cv.Required(CONF_ZONE): cv.int_range(min=1, max=MAX_ZONES),
                    **{cv.Optional(key): schema for key, schema in entities.items()},
                }
            )
        ),
        validate_unique_zones,
    )


def get_hub_config(config):
    """The configuration of the hub of a platform, during final validation."""
    full_config = fv.full_config.get()
    hub_path = full_config.get_path_for_id(config[CONF_KYO_ALARM_ID])[:-1]
    return full_config.get_config_for_path(hub_path)


def final_validate_zones(config):
    """Check the zone numbers of a platform against the model of its hub."""
    model = get_hub_config(config)[CONF_MODEL]
    for index, zone in enumerate(config.get(CONF_ZONES, [])):
        if (number := zone[CONF_ZONE]) > MODELS[model]:
            raise cv.Invalid(
                f"Zone {number} out of range, {model} has {MODELS[model]} zones",
                path=[CONF_ZONES, index, CONF_ZONE],
            )
    return config


CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(KyoAlarmComponent),
            cv.Optional(CONF_MODEL, default="KYO32G"): cv.one_of(*MODELS, upper=True),
            cv.Optional(CONF_TIME_ID): cv.use_id(time.RealTimeClock),
            # The panel clock has a resolution of one second. At most 30 minutes, so that DST changes are corrected
            cv.Optional(CONF_CLOCK_MAX_DRIFT, default="30s"): cv.All(
                cv.positive_time_period_seconds,
                cv.Range(min=cv.TimePeriod(seconds=5), max=cv.TimePeriod(minutes=30)),
            ),
            # Only the texts of one language are compiled in, so it is the same for all hubs
            cv.Optional(CONF_LANGUAGE, default="en"): cv.one_of(*LANGUAGES, lower=True),
            cv.Optional(CONF_ON_EVENT): automation.validate_automation({}),
            # A UART for another program, e.g. the programming software of the panel through a uart_tcp server
            cv.Optional(CONF_PASSTHROUGH): cv.Schema(
                {
                    cv.Required(CONF_ID): cv.declare_id(KyoPassthroughPort),
                    cv.Optional(CONF_IDLE_TIMEOUT, default="30min"): cv.All(
                        cv.positive_time_period_milliseconds,
                        cv.Range(
                            min=cv.TimePeriod(minutes=1), max=cv.TimePeriod(hours=24)
                        ),
                    ),
                }
            ),
        }
    )
    .extend(cv.polling_component_schema("1s"))
    .extend(uart.UART_DEVICE_SCHEMA),
    # The platforms create their entities with the sub_* helpers (e.g. binary_sensor.sub_binary_sensors), added in
    # ESPHome 2026.10.0. Without this check older versions fail during code generation with an AttributeError
    cv.require_esphome_version(2026, 10, 0),
)

_final_validate_uart = uart.final_validate_device_schema(
    "kyo_alarm",
    baud_rate=9600,
    require_tx=True,
    require_rx=True,
    data_bits=8,
    parity="EVEN",
    stop_bits=1,
)


def final_validate(config):
    uart_id = str(config[CONF_UART_ID])
    for hub in fv.full_config.get().get("kyo_alarm", []):
        if CONF_PASSTHROUGH in hub and str(hub[CONF_PASSTHROUGH][CONF_ID]) == uart_id:
            raise cv.Invalid(
                f"'{uart_id}' is the passthrough port of a kyo_alarm hub, not the UART of a panel",
                path=[CONF_UART_ID],
            )
    return _final_validate_uart(config)


FINAL_VALIDATE_SCHEMA = final_validate


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    await uart.register_uart_device(var, config)

    model = config[CONF_MODEL]
    cg.add(var.set_model(model, MODELS[model]))
    cg.add(var.set_component_version(component_version(Path(__file__).parent)))

    if time_id := config.get(CONF_TIME_ID):
        cg.add(var.set_time(await cg.get_variable(time_id)))
        cg.add(var.set_clock_max_drift(config[CONF_CLOCK_MAX_DRIFT]))

    if config[CONF_LANGUAGE] == "it":
        cg.add_define("USE_KYO_ALARM_EVENT_LANGUAGE_IT")
    if passthrough := config.get(CONF_PASSTHROUGH):
        cg.add_define("USE_KYO_ALARM_PASSTHROUGH")
        port = cg.new_Pvariable(passthrough[CONF_ID], var)
        cg.add(var.set_passthrough_port(port))
        cg.add(var.set_passthrough_idle_timeout(passthrough[CONF_IDLE_TIMEOUT]))
    if on_event := config.get(CONF_ON_EVENT):
        enable_event_log()
        for conf in on_event:
            await automation.build_callback_automation(
                var, "add_on_event_callback", [(KyoEventConstRef, "event")], conf
            )


@automation.register_action(
    "kyo_alarm.read_raw",
    ReadRawAction,
    cv.Schema(
        {
            cv.GenerateID(): cv.use_id(KyoAlarmComponent),
            cv.Required(CONF_REQUEST): cv.templatable(cv.string),
        }
    ),
    synchronous=False,
)
async def read_raw_to_code(config, action_id, template_arg, args):
    var = cg.new_Pvariable(action_id, template_arg)
    await cg.register_parented(var, config[CONF_ID])
    request = await cg.templatable(config[CONF_REQUEST], args, cg.std_string)
    cg.add(var.set_request(request))
    return var
