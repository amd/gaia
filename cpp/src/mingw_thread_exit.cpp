// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// GCC on MinGW frees a thread's thread_local storage before it runs the destructors of
// the objects in it, so any such object with a destructor (cpp-httplib has some)
// corrupts the heap when its thread ends. This __cxa_thread_atexit, linked ahead
// of the runtime's own, runs the destructors first.

#include <pthread.h>

#include <cstdlib>
#include <new>

namespace {

struct Entry {
    void (*destroy)(void*);
    void* object;
    Entry* next;
};

pthread_key_t entriesKey;
thread_local volatile bool storageUsed = false;

void destroyAll(void* head) {
    while (head) {
        Entry* entry = static_cast<Entry*>(head);
        pthread_setspecific(entriesKey, entry->next);
        entry->destroy(entry->object);
        delete entry;
        head = pthread_getspecific(entriesKey);  // a destructor may have added more
    }
}

// winpthreads runs the newest key's destructor first, so the runtime's storage key must exist before ours.
__attribute__((constructor(101))) void createKey() {
    storageUsed = true;
    if (pthread_key_create(&entriesKey, destroyAll) != 0) std::abort();
}

}  // namespace

extern "C" int __cxa_thread_atexit(void (*destroy)(void*), void* object, void* /*dso*/) {
    Entry* entry = new (std::nothrow) Entry{destroy, object, static_cast<Entry*>(pthread_getspecific(entriesKey))};
    if (!entry) return -1;
    return pthread_setspecific(entriesKey, entry);
}
