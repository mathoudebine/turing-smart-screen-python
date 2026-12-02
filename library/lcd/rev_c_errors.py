# SPDX-License-Identifier: GPL-3.0-or-later
#
# turing-smart-screen-python - a Python system monitor and library for USB-C displays like Turing Smart Screen or XuanFang
# https://github.com/mathoudebine/turing-smart-screen-python/
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

# Errors of the rev C video face driver (library/lcd/lcd_comm_rev_c_video.py) and of the program using it.


class VideoFaceError(Exception):
    """Base class of the errors raised by the video face driver."""


class DeviceError(VideoFaceError):
    """Recoverable error: serial failure, unexpected or missing reply. The caller can back off and reconnect."""


class UploadSizeError(DeviceError):
    """The screen did not store the whole video (storage full?) although the serial link worked."""


class StopRequested(VideoFaceError):
    """The program was asked to stop (Ctrl-C / SIGTERM) while a long operation was running."""


class FatalError(VideoFaceError):
    """Unrecoverable error (configuration, unsupported screen, video too large, upload failing...): retrying the
    same thing cannot succeed, so the caller should exit with `exit_code` and a clear message."""

    def __init__(self, message: str, exit_code: int = 2):
        super().__init__(message)
        self.exit_code = exit_code
