# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Linux Device SDK."""

__version__ = "0.2.14rc10"


def build_info() -> dict:
    """The commit this copy was built from: build.json in a release zip, else the
    git checkout it runs from, else {} (device.health "build")."""
    import json
    import os
    import subprocess
    import pkgutil
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        # Through the package's loader: on Android the package lives inside the APK's
        # zip (Chaquopy), where open() on a path next to __file__ finds nothing.
        data = pkgutil.get_data(__name__, "build.json")
        info = json.loads(data.decode("utf-8")) if data else None
        if isinstance(info, dict):
            return info
    except (OSError, ValueError):
        pass
    root = os.path.dirname(here)
    if os.path.isdir(os.path.join(root, ".git")):
        try:
            commit = subprocess.run(["git", "rev-parse", "--short=12", "HEAD"], cwd=root,
                                    capture_output=True, text=True, timeout=5,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if commit.returncode == 0 and commit.stdout.strip():
                return {"commit": commit.stdout.strip(), "source": "git checkout"}
        except (OSError, subprocess.SubprocessError):
            pass
    return {}
