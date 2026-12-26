# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The collected test items never slow a test down.

Python stops every thread while it scans all tracked objects. With the whole
suite collected that took over 3 seconds, so unrelated timing tests failed at
random.
"""

import gc


def test_a_full_collection_skips_the_collected_test_items(request):
    tracked = {id(obj) for obj in gc.get_objects()}
    items = request.session.items
    assert items
    assert not [item.nodeid for item in items if id(item) in tracked]
