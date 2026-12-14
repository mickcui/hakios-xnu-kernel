/* 23G90 QEMU test only. Only one new link on a throwaway, read-only tools disk. */
#define CACHES "/System/Library/Caches"
#define CACHE_DIR CACHES "/com.apple.dyld"
#define OS "/System/Cryptexes/OS"
#define OVERLAY "/private/preboot/redwood/cache-links"

static void check_link(const char *path)
{
    char buf[sizeof(OS CACHE_DIR)];
    ssize_t n = readlink(path, buf, sizeof(buf));
    if (n < 0) stop(path);
    if ((size_t)n != sizeof(buf) - 1 || memcmp(buf, OS CACHE_DIR, sizeof(buf) - 1)) {
        errno = 0;
        stop("unexpected link target");
    }
}

static void require_kind(const char *path, int kind, struct stat *st)
{
    if (lstat(path, st)) stop(path);
    if ((st->st_mode & S_IFMT) != kind) {
        errno = 0;
        stop(path);
    }
}

static void same_node(const struct stat *before, const struct stat *after)
{
    if (before->st_ino != after->st_ino || before->st_dev != after->st_dev ||
        before->st_mode != after->st_mode || before->st_size != after->st_size ||
        before->st_uid != after->st_uid || before->st_gid != after->st_gid) {
        errno = 0;
        stop("node identity changed");
    }
}

static void mount_cache_link(void)
{
    struct stat a, b, k, f;
    require_kind(CACHES, S_IFDIR, &a);
    require_kind(CACHES "/com.apple.kernelcaches", S_IFDIR, &k);
    require_kind(CACHES "/com.apple.factorydata", S_IFLNK, &f);
    if (lstat(CACHE_DIR, &a) == 0 || errno != 2 /* ENOENT */) stop("cache path not absent");
    require_kind(OS CACHE_DIR, S_IFDIR, &a);
    require_kind(OVERLAY, S_IFDIR, &b);
    check_link(OVERLAY "/com.apple.dyld");
    if (mount("bindfs", CACHES, MNT_RDONLY | MNT_UNION, (void *)OVERLAY)) stop("cache mount");
    check_link(CACHE_DIR);
    if (stat(CACHE_DIR, &b)) stop(CACHE_DIR);
    same_node(&a, &b);
    require_kind(CACHES "/com.apple.kernelcaches", S_IFDIR, &a);
    same_node(&k, &a);
    require_kind(CACHES "/com.apple.factorydata", S_IFLNK, &a);
    same_node(&f, &a);
    static const struct { const char *path; long long length; } paths[] = {
#include "cache-paths.h"
    };
    for (size_t i = 0; i < sizeof(paths)/sizeof(paths[0]); ++i) {
        require_kind(paths[i].path, S_IFREG, &a);
        require_kind(paths[i].path + sizeof(OS) - 1, S_IFREG, &b);
        same_node(&a, &b);
        if (a.st_size != paths[i].length) { errno = 0; stop(paths[i].path); }
    }
    printf("IOS26_CACHE: readonly union preserved=2 identical=%d\n",
        (int)(sizeof(paths)/sizeof(paths[0])));
}
