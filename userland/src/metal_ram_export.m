/* Diagnostic rc.jobs program. Snapshot one RAM cache after the workload, then
 * send a checksummed compressed stream through the existing local console log.
 * tools/metal-ram-seed.py reconstructs it from overlapping live snapshots. */
#import <Foundation/Foundation.h>
#include <CommonCrypto/CommonDigest.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <unistd.h>
#include <zlib.h>

enum { max_stage = 1 << 20, max_snapshot = 16 << 20, max_wire = 2 << 20, chunk = 192 };

static BOOL append_stage(NSMutableData *archive, int dir, const char *name)
{
    struct stat st;
    int fd = openat(dir, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return NO;
    BOOL valid = fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_nlink == 1 &&
        st.st_size > 4 && st.st_size <= max_stage &&
        archive.length + 36 + (size_t)st.st_size <= max_snapshot;
    if (valid) {
        NSMutableData *data = [NSMutableData dataWithLength:(NSUInteger)st.st_size];
        uint8_t *out = data.mutableBytes;
        size_t used = 0;
        while (used < data.length) {
            ssize_t n = read(fd, out + used, data.length - used);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) break;
            used += (size_t)n;
        }
        uint8_t extra;
        valid = used == data.length && read(fd, &extra, 1) == 0 && memcmp(out, "HMCS", 4) == 0;
        if (valid) {
            uint32_t length = CFSwapInt32HostToLittle((uint32_t)data.length);
            [archive appendBytes:name length:32];
            [archive appendBytes:&length length:4];
            [archive appendData:data];
        }
    }
    close(fd);
    return valid;
}

static BOOL collect(NSMutableData *archive, const char *path)
{
    int fd = open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    if (fd < 0) return NO;
    struct statfs fs;
    DIR *dir = NULL;
    if (fstatfs(fd, &fs) == 0 && strcmp(fs.f_fstypename, "ramfs") == 0)
        dir = fdopendir(fd);
    if (!dir) { close(fd); return NO; }
    unsigned count = 0;
    BOOL ok = YES;
    while (ok) {
        errno = 0;
        struct dirent *entry = readdir(dir);
        if (!entry) { ok = errno == 0; break; }
        const char *name = entry->d_name;
        if (strspn(name, "0123456789abcdef") != 32 || strcmp(name + 32, ".stage") != 0) continue;
        @autoreleasepool {
            ok = ++count <= 1024 && append_stage(archive, fd, name);
        }
    }
    closedir(dir);
    return ok && count > 0;
}

int main(int argc, char **argv)
{
    @autoreleasepool {
        if (argc != 2 || (strcmp(argv[1], "db") && strcmp(argv[1], "tmp"))) {
            fprintf(stderr, "usage: metal_ram_export db|tmp\n");
            return 2;
        }
        const char *path = !strcmp(argv[1], "db") ? "/private/var/db/hakios-metal-cache" :
                                                   "/private/var/tmp/hakios-metal-cache";
        NSMutableData *archive = [NSMutableData data];
        if (!collect(archive, path)) {
            fprintf(stderr, "metal_ram_export: no complete stage snapshot from RAM at %s\n", path);
            return 1;
        }
        NSMutableData *wire = [NSMutableData dataWithLength:max_wire];
        uLongf length = wire.length;
        if (compress2(wire.mutableBytes, &length, archive.bytes, archive.length, Z_BEST_SPEED) != Z_OK) {
            fprintf(stderr, "metal_ram_export: compressed snapshot exceeds limit or compression failed\n");
            return 1;
        }
        unsigned char digest[CC_SHA256_DIGEST_LENGTH];
        CC_SHA256(wire.bytes, (CC_LONG)length, digest);
        char id[2 * CC_SHA256_DIGEST_LENGTH + 1];
        for (size_t i = 0; i < sizeof(digest); i++) snprintf(id + 2*i, 3, "%02x", digest[i]);
        for (size_t pos = 0; pos < length; pos += chunk) {
            @autoreleasepool {
                NSData *part = [wire subdataWithRange:NSMakeRange(pos, MIN(chunk, length - pos))];
                NSString *encoded = [part base64EncodedStringWithOptions:0];
                if (printf("hmseed1 %s %lu %zu %s\n", id, length, pos, encoded.UTF8String) < 0 ||
                    fflush(stdout) == EOF) return 1;
            }
            usleep(10000); /* allow xl's periodic live-log snapshots to overlap */
        }
        return 0;
    }
}
