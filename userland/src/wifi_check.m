#import <Foundation/Foundation.h>
/* Present in the system library, but unavailable to public iOS SDK clients. */
typedef const struct __SCDynamicStore *SCDynamicStoreRef;
extern SCDynamicStoreRef SCDynamicStoreCreate(CFAllocatorRef, CFStringRef, void *, void *);
extern CFPropertyListRef SCDynamicStoreCopyValue(SCDynamicStoreRef, CFStringRef);
#include <sys/socket.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct wifi_request {
    char interface[16];
    int32_t type, value;
    uint32_t length;
    uint64_t data __attribute__((aligned(8)));
};
_Static_assert(sizeof(struct wifi_request) == 40, "Apple80211 socket request ABI");

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}

static int query(int fd, int type, void *data, unsigned length, struct wifi_request *answer) {
    struct wifi_request request = { .interface = "en0", .type = type, .length = length,
        .data = (uintptr_t)data };
    int error = ioctl(fd, 0xc02869c9u, &request) == 0 ? 0 : errno;
    if (answer) *answer = request;
    return error;
}

static bool snapshot(int fd, unsigned sample) {
    struct wifi_request state = {0}, ssid = {0};
    uint8_t name[32] = {0};
    struct { uint32_t version, radios, unit; int32_t each[4], all, each_ext[4], all_ext; } signal = {0};
    struct { uint32_t version, radios, state[4]; } power = {0};
    struct { uint32_t version, lower, upper, extended; } auth = {0};
    int se = query(fd, 13, NULL, 0, &state);
    int ne = query(fd, 1, name, sizeof(name), &ssid);
    int re = query(fd, 16, &signal, sizeof(signal), NULL);
    int pe = query(fd, 19, &power, sizeof(power), NULL);
    int ae = query(fd, 2, &auth, sizeof(auth), NULL);
    SCDynamicStoreRef store = SCDynamicStoreCreate(NULL, CFSTR("wifi_check"), NULL, NULL);
    NSDictionary *ipv4 = store ? CFBridgingRelease(SCDynamicStoreCopyValue(store, CFSTR("State:/Network/Global/IPv4"))) : nil;
    NSDictionary *dns = store ? CFBridgingRelease(SCDynamicStoreCopyValue(store, CFSTR("State:/Network/Global/DNS"))) : nil;
    if (store) CFRelease(store);
    bool routed = [ipv4 isKindOfClass:NSDictionary.class] && [ipv4[@"PrimaryInterface"] isEqual:@"en0"];
    bool resolver = [dns isKindOfClass:NSDictionary.class] && [dns[@"ServerAddresses"] isKindOfClass:NSArray.class] && [dns[@"ServerAddresses"] count] > 0;
    bool valid = se == 0 && state.value == 4 && ne == 0 && ssid.length > 0 && ssid.length <= 32 &&
        re == 0 && signal.radios == 1 && pe == 0 && power.radios == 1 && power.state[0] == 1 && ae == 0 && routed && resolver;
    printf("wifi_check: sample=%u state=%d/%d ssid_len=%u/%d rssi=%d/%d power=%u/%d auth=%u/%d route_en0=%d dns=%d %s\n",
        sample, state.value, se, ssid.length, ne, signal.all, re, power.state[0], pe, auth.upper, ae,
        routed, resolver, valid ? "PASS" : "FAIL");
    return valid;
}

@interface WiFiTransfer : NSObject <NSURLSessionDataDelegate>
@property(nonatomic, strong) dispatch_semaphore_t done;
@property(nonatomic) uint64_t bytes;
@property(nonatomic) NSInteger status;
@property(nonatomic) NSInteger errorCode;
@property(nonatomic) BOOL tooLarge;
@property(nonatomic) BOOL rejected;
@end
@implementation WiFiTransfer
- (instancetype)init {
    if ((self = [super init])) _done = dispatch_semaphore_create(0);
    return self;
}
- (void)URLSession:(NSURLSession *)session dataTask:(NSURLSessionDataTask *)task
    didReceiveResponse:(NSURLResponse *)response completionHandler:(void (^)(NSURLSessionResponseDisposition))handler {
    self.status = [response isKindOfClass:NSHTTPURLResponse.class] ? ((NSHTTPURLResponse *)response).statusCode : 0;
    if (response.expectedContentLength > 16 * 1024 * 1024 || self.status != 200) {
        self.rejected = YES;
        handler(NSURLSessionResponseCancel);
    } else {
        handler(NSURLSessionResponseAllow);
    }
}
- (void)URLSession:(NSURLSession *)session dataTask:(NSURLSessionDataTask *)task didReceiveData:(NSData *)data {
    self.bytes += data.length;
    if (self.bytes > 16 * 1024 * 1024) { self.tooLarge = YES; [task cancel]; }
}
- (void)URLSession:(NSURLSession *)session task:(NSURLSessionTask *)task
    willPerformHTTPRedirection:(NSHTTPURLResponse *)response newRequest:(NSURLRequest *)request
    completionHandler:(void (^)(NSURLRequest *))handler {
    self.rejected = YES;
    handler(nil);
}
- (void)URLSession:(NSURLSession *)session task:(NSURLSessionTask *)task didCompleteWithError:(NSError *)error {
    self.errorCode = error.code;
    dispatch_semaphore_signal(self.done);
}
@end

static bool transfer(NSURL *url, uint64_t *total, double *elapsed, double budget) {
    WiFiTransfer *result = [WiFiTransfer new];
    NSURLSessionConfiguration *config = NSURLSessionConfiguration.ephemeralSessionConfiguration;
    config.URLCache = nil;
    config.HTTPCookieStorage = nil;
    config.requestCachePolicy = NSURLRequestReloadIgnoringLocalCacheData;
    config.timeoutIntervalForRequest = MIN(10, budget);
    config.timeoutIntervalForResource = MIN(15, budget);
    NSOperationQueue *queue = [NSOperationQueue new];
    queue.maxConcurrentOperationCount = 1;
    NSURLSession *session = [NSURLSession sessionWithConfiguration:config delegate:result delegateQueue:queue];
    NSURLSessionDataTask *task = [session dataTaskWithURL:url];
    double start = now();
    [task resume];
    bool timeout = dispatch_semaphore_wait(result.done, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(budget * NSEC_PER_SEC))) != 0;
    if (timeout) {
        [task cancel];
        [session invalidateAndCancel];
        printf("wifi_check: transfer FAIL deadline exceeded\n");
        return false;
    }
    double duration = now() - start;
    bool ok = result.errorCode == 0 && result.status == 200 && result.bytes > 0 && !result.tooLarge && !result.rejected;
    printf("wifi_check: transfer %s status=%ld error=%ld bytes=%llu seconds=%.3f effective_mbps=%.3f\n",
        ok ? "PASS" : "FAIL", (long)result.status, (long)result.errorCode,
        (unsigned long long)result.bytes, duration, duration > 0 ? result.bytes * 8 / duration / 1e6 : 0);
    if (ok) { *total += result.bytes; *elapsed += duration; }
    [session finishTasksAndInvalidate];
    return ok;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        unsigned seconds = 0;
        NSURL *url = nil;
        for (int i = 1; i < argc; i++) {
            if (!strcmp(argv[i], "--seconds") && i + 1 < argc) {
                char *end = NULL;
                errno = 0;
                unsigned long value = strtoul(argv[++i], &end, 10);
                if (errno || !argv[i][0] || *end || value > 3600 || (value && value < 60)) goto usage;
                seconds = (unsigned)value;
            } else if (!strcmp(argv[i], "--url") && i + 1 < argc) {
                url = [NSURL URLWithString:@(argv[++i])];
                if (!url.host.length || url.user || url.password ||
                    !([url.scheme isEqual:@"https"] || [url.scheme isEqual:@"http"])) goto usage;
            } else goto usage;
        }
        setvbuf(stdout, NULL, _IOLBF, 0);
        int fd = socket(AF_INET, SOCK_DGRAM, 0);
        if (fd < 0) { perror("wifi_check: socket"); return 1; }
        double start = now(), deadline = start + seconds, downloadTime = 0;
        uint64_t bytes = 0;
        unsigned samples = 0, failures = 0, transfers = 0;
        printf("wifi_check: begin seconds=%u traffic=%s (no UI/roaming claim)\n", seconds, url ? "explicit URL" : "none");
        do {
            @autoreleasepool {
                if (!snapshot(fd, ++samples)) failures++;
                double remaining = seconds ? deadline - now() : 20;
                if (url && remaining > 0) {
                    transfers++;
                    if (!transfer(url, &bytes, &downloadTime, MIN(20, remaining))) failures++;
                }
            }
            double remaining = deadline - now();
            if (!seconds || remaining <= 0) break;
            usleep((useconds_t)(MIN(5, remaining) * 1e6));
        } while (now() < deadline);
        close(fd);
        bool pass = failures == 0 && samples > 0 && (!url || transfers > 0);
        printf("wifi_check: summary samples=%u transfers=%u failures=%u bytes=%llu elapsed=%.1f effective_download_mbps=%.3f result=%s\n",
            samples, transfers, failures, (unsigned long long)bytes, now() - start,
            downloadTime > 0 ? bytes * 8 / downloadTime / 1e6 : 0, pass ? "PASS" : "FAIL");
        return pass ? 0 : 1;
    usage:
        fprintf(stderr, "usage: wifi_check [--seconds 0|60..3600] [--url http(s)://host/file]\n"
            "No traffic without --url. Use an authorized 1..16 MiB test file; redirects fail.\n");
        return 2;
    }
}
