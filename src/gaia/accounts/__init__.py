# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Accounts: several people (or one person's work and private life) on one PC.

Each account keeps its own chats, memory, documents, connectors, skills,
schedules and per-agent settings; the PC shares models, Lemonade and machine
settings. See ``docs/guides/accounts.mdx``.

- :mod:`gaia.home` resolves the account folder (``gaia_home()``).
- :mod:`gaia.accounts.registry` keeps the list of accounts and who may do what.
- :mod:`gaia.accounts.locks` hashes and checks PINs and passphrases.
- :mod:`gaia.accounts.migrate` makes the first account from today's data.
- :mod:`gaia.accounts.restrictions` holds guests to what the administrator allows.
- :mod:`gaia.accounts.backends` runs one Agent UI backend per open account.

Kept import-light: :mod:`gaia.config` imports :mod:`gaia.accounts.keys`.
"""
