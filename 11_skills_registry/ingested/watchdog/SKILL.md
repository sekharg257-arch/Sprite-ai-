---
name: watchdog
description: PyPI Python Versions GitHub Build Status Documentation Status GitHub License Become **my boss** to help me work on this awesome software, and make the (Python, 
---
# gorakhargosh/watchdog

- Source: `https://github.com/gorakhargosh/watchdog.git`
- Local path: `13_vendor_reference/watchdog`
- Commit: `bd311f9` | License: `Apache-2.0`
- Stack: Python

## Capabilities Summary
PyPI Python Versions GitHub Build Status Documentation Status GitHub License Become **my boss** to help me work on this awesome software, and make the world better: Python API and shell utilities to monitor file system events. Browse the documentation_ online. Works on 3.11+. Example API Usage A simple program that uses watchdog to monitor directories specified as command-line arguments and logs events generated: .. code-block:: python from watchdog.events import FileSystemEvent, FileSystemEventHandler from watchdog.observers import Observer class MyEventHandler(FileSystemEventHandler): def on_any_event(self, event: FileSystemEvent) -> None: event_handler = MyEventHandler() observer = Observer() paths = sys.argv[1:] if len(sys.argv) > 1 else ["."] for path in paths: observer.schedule(event_handler, path, recursive=True) observer.start() time.sleep(1) observer.stop() observer.join() Alter

Quarantined reference pointer: retrieved lazily via FTS5 so 60+ repos consume <5 MB RAM; never hot-load untrusted code in-process.
