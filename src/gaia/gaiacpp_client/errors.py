# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What can go wrong between a Python caller and gaiacpp."""


class GaiacppError(RuntimeError):
    """Base class: gaiacpp could not be started, driven or understood."""


class GaiacppNotFoundError(GaiacppError):
    """No usable gaiacpp binary; the message says where it was looked for and how to get one."""


class GaiacppExitedError(GaiacppError):
    """gaiacpp ended before it finished answering."""

    def __init__(self, message: str, returncode=None, stderr: str = ""):
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


class GaiacppProtocolError(GaiacppError):
    """gaiacpp wrote something that is not its protocol."""


class GaiacppTimeoutError(GaiacppError):
    """gaiacpp did not finish in the time the caller gave it."""
