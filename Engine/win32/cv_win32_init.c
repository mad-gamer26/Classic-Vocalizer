/* Windows-only: make every file the engine opens binary.
 *
 * Windows opens files in text mode by default, which turns CR LF into LF on the way in. The
 * engine reads nothing but binary voice data, and the guest code does its own `fopen` calls
 * whose mode strings this side cannot change, so the default is set once for the whole module
 * instead.
 *
 * The whole file is behind _WIN32 because the Xcode project builds everything under Engine/,
 * and this must compile to nothing there.
 */
#ifdef _WIN32

#include <fcntl.h>
#include <stdlib.h>

__attribute__((constructor))
static void cv_force_binary_mode(void) {
    _set_fmode(_O_BINARY);
}

#endif /* _WIN32 */
