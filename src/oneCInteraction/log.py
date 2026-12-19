import logging
import os
from datetime import datetime
import sys
import threading

_log_lock = threading.Lock()

# Determine the root directory of the project importing this library
def _is_system_dir(path: str) -> bool:
    try:
        norm = os.path.abspath(path).lower()
        for prefix in (sys.prefix, sys.base_prefix, getattr(sys, 'exec_prefix', None)):
            if prefix and norm.startswith(os.path.abspath(prefix).lower()):
                return True
    except Exception:
        pass
    return False

def get_logs_dir() -> str:
    env_logs_dir = os.environ.get('ONEC_LOGS_DIR') or os.environ.get('LOGS_DIR')
    if env_logs_dir:
        return os.path.abspath(env_logs_dir)

    main_module = sys.modules.get('__main__')
    if main_module and hasattr(main_module, '__file__') and main_module.__file__:
        candidate = os.path.dirname(os.path.abspath(main_module.__file__))
    elif sys.argv and sys.argv[0]:
        candidate = os.path.dirname(os.path.abspath(sys.argv[0]))
    else:
        candidate = os.getcwd()

    while candidate and not os.path.isdir(candidate):
        parent = os.path.dirname(candidate)
        if parent == candidate:
            candidate = os.getcwd()
            break
        candidate = parent

    # If the entry point is located in a known subfolder like manager, bot_manager, scripts, bin, tests
    # and the parent directory has a 'logs' directory, main.py, or config, treat the parent directory as project_root
    if candidate:
        sub_name = os.path.basename(candidate).lower()
        if sub_name in ("manager", "bot_manager", "scripts", "bin", "tests"):
            parent = os.path.dirname(candidate)
            if (
                os.path.exists(os.path.join(parent, "logs")) or
                os.path.exists(os.path.join(parent, "main.py")) or
                os.path.exists(os.path.join(parent, "data", "config.json"))
            ):
                candidate = parent

    if not candidate or _is_system_dir(candidate):
        project_root = os.getcwd()
    else:
        project_root = candidate

    return os.path.join(project_root, 'logs')

LOGS_DIR = get_logs_dir()

_logs_dir_cache = {}


def _cached_logs_dir() -> str:
    """get_logs_dir() walks the file system; cache it per (env, __main__) so log_sys stays cheap in loops."""
    main_module = sys.modules.get('__main__')
    key = (os.environ.get('ONEC_LOGS_DIR'), os.environ.get('LOGS_DIR'),
           getattr(main_module, '__file__', None), sys.argv[0] if sys.argv else None)
    if key not in _logs_dir_cache:
        _logs_dir_cache.clear()
        _logs_dir_cache[key] = get_logs_dir()
    return _logs_dir_cache[key]


# Standard logging: the library logs to `logging.getLogger("oneCInteraction.<module>")`. A NullHandler is attached, so
# an application that configures `logging` itself gets the records (and can set levels/rotation as it likes).
logging.getLogger("oneCInteraction").addHandler(logging.NullHandler())
N_MAX_LOG_BYTES = 5 * 1024 * 1024   # a per-module log file is rotated to <name>.log.1 above this size


def _file_logging_enabled() -> bool:
    return os.environ.get("ONEC_LOG_FILES", "1").strip().lower() not in ("0", "false", "no", "off")


def log_sys(message, errorFlag = 0, user_id = None):
    """Compatibility wrapper (used by the consumer projects for their own logs too): forwards to `logging` and, unless
    ONEC_LOG_FILES=0, still appends to logs/system/<calling module>.log (rotated at 5 MB)."""
    caller_filename = "system"
    try:
        # sys._getframe is O(1); inspect.stack() read source files for the whole stack on every call
        caller_filename = os.path.basename(sys._getframe(1).f_code.co_filename)
    except Exception:
        pass

    s_module = caller_filename.split('.')[0]
    logging.getLogger(f"oneCInteraction.{s_module}" if s_module != "system" else "oneCInteraction").log(
        logging.ERROR if errorFlag else logging.INFO, "%s", message)
    if not _file_logging_enabled():
        return

    log_filename = f"{s_module}.log"
    s_level = '[ERROR]' if errorFlag else '\t'
    log_text = f"[{datetime.now().strftime('%H:%M %d.%m.%Y')}]{s_level} {message}\n"

    current_logs_dir = _cached_logs_dir()
    try:
        folder_path = os.path.join(current_logs_dir, 'system')
        os.makedirs(folder_path, exist_ok=True)
        log_path = os.path.join(folder_path, log_filename)
        log(log_path, log_text)
    except Exception:
        try:
            cwd_folder = os.path.join(os.getcwd(), 'logs', 'system')
            os.makedirs(cwd_folder, exist_ok=True)
            log_path = os.path.join(cwd_folder, log_filename)
            log(log_path, log_text)
        except Exception:
            try:
                prefix = "[ERROR]" if errorFlag else "[INFO]"
                sys.stderr.write(f"{prefix} [{log_filename}] {message}\n")
            except Exception:
                pass

def log(file_path, log_text):
    with _log_lock:
        try:
            if os.path.getsize(file_path) > N_MAX_LOG_BYTES:
                os.replace(file_path, file_path + ".1")
        except OSError:
            pass
        with open(file_path, "a", encoding="utf-8") as f:
            f.write(log_text)
