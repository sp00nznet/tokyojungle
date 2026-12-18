/* Title-side platform include.
 *
 * Windows: the real <windows.h>, unchanged.
 * POSIX:   ps3recomp's runtime/platform/win32_compat.h, the runtime's tested
 *          implementation of the Win32 synchronisation/timing/thread subset
 *          (SRW locks, condition variables, waitable events, CreateThread,
 *          WaitFor*, QueryPerformanceCounter, 32-bit LONG interlocked ops).
 *          It deliberately omits debugger-grade facilities (SuspendThread of
 *          a running thread, Get/SetThreadContext, DuplicateHandle, module
 *          queries); title code that uses those must be guarded with _WIN32
 *          and fail visibly on POSIX instead of pretending to work.
 *
 * Host TLS keeps its __declspec(thread) spelling everywhere (title, runtime
 * ppu_loader.cpp, generated code). On POSIX CMake force-includes
 * msvc_compat.h, which maps it to __thread. Never use -fdeclspec for this:
 * Clang on ELF targets ignores the `thread` attribute there and silently
 * emits an ordinary shared global. */
#ifndef TJ_PLATFORM_H
#define TJ_PLATFORM_H

#ifdef _WIN32
#  include <windows.h>
#else
#  include "win32_compat.h"
#  include <stdlib.h>
/* Process environment: _putenv_s(name, value) has setenv(name, value, 1)
 * semantics (copying, overwriting); both return 0 on success. */
static inline int tj_putenv_s(const char* name, const char* value)
{
    return setenv(name, value, 1) == 0 ? 0 : -1;
}
#  ifndef _putenv_s
#    define _putenv_s tj_putenv_s
#  endif
#endif

#endif /* TJ_PLATFORM_H */
