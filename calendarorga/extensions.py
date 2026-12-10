# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""Shared Flask extension instances for calendarorga."""

from flask_sqlalchemy import SQLAlchemy

# Initialised without an app here; init_app() is called in create_app().
db = SQLAlchemy()
