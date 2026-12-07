/*
 * libhakios.tweaks.dylib: the tweak loader of this port.
 *
 * A tweak is a dylib that a package manager put in /var/jb/usr/lib/TweakInject, beside a property
 * list of the same name whose Filter says which programs it belongs in. Something has to be inside
 * every program to read that directory and open the tweaks that name it; on a jailbroken phone the
 * jailbreak's own hook does it, and ElleKit ships one (ellekit/libinjector.dylib). That one opens
 * here but loads nothing and says nothing about why, so this is ours, which says what it does.
 *
 * ElleKit is still what does the work a tweak asks for: the tweaks link against
 * /var/jb/usr/lib/libsubstrate.dylib (libhooker, CydiaSubstrate), which is ElleKit's libellekit,
 * and that is the engine that replaces functions and methods. Only the finding and opening is ours.
 *
 * It goes into a program either as the one library the kernel inserts (etc/inject.conf, see
 * src/init.c) or because a library of ours that is already there opens it (src/inject_sb.c does,
 * for SpringBoard). Loading it twice is harmless: the second time does nothing.
 *
 * A Filter says any of:
 *   Bundles       the identifier of the program's main bundle (com.apple.springboard)
 *   Executables   the file name of the program (SpringBoard)
 *   Classes       an Objective-C class the program has
 * and takes the tweak if any of them matches, unless Mode is "Any", where all must. A list with no
 * Filter at all belongs in every program, as it does on a phone.
 */
#include <CoreFoundation/CoreFoundation.h>
#include <dirent.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <mach-o/dyld.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <unistd.h>

/*
 * Both places a package may put a tweak: the one ElleKit uses now, and the one Cydia Substrate used,
 * which is a symbolic link to it on a phone -- but a package unpacked on this machine can leave it a
 * real directory, and some packages still write there. Looking in both costs nothing.
 */
static const char *const tweak_dirs[] = {
	"/var/jb/usr/lib/TweakInject",
	"/var/jb/Library/MobileSubstrate/DynamicLibraries",
};

static void
say(const char *format, ...)
{
	char line[512];
	va_list args;
	int n, fd;

	va_start(args, format);
	n = vsnprintf(line, sizeof(line), format, args);
	va_end(args);
	if (n <= 0) {
		return;
	}
	fd = open("/dev/console", O_WRONLY | O_NOCTTY);
	if (fd >= 0) {
		(void)write(fd, line, (size_t)(n < (int)sizeof(line) ? n : (int)sizeof(line) - 1));
		close(fd);
	}
}

/* The name this program was started as, and its bundle identifier when it has one yet. */
static const char *
executable_name(void)
{
	static char path[1024];
	uint32_t size = sizeof(path);
	char *slash;

	if (_NSGetExecutablePath(path, &size) != 0) {
		return NULL;
	}
	slash = strrchr(path, '/');
	return slash != NULL ? slash + 1 : path;
}

static bool
bundle_identifier(char *out, size_t size)
{
	CFBundleRef bundle = CFBundleGetMainBundle();
	CFStringRef identifier;

	if (bundle == NULL) {
		return false;
	}
	identifier = CFBundleGetIdentifier(bundle);
	return identifier != NULL && CFStringGetCString(identifier, out, (CFIndex)size, kCFStringEncodingUTF8);
}

/* Does this array of strings hold `want`? */
static bool
array_has(CFArrayRef array, const char *want)
{
	CFIndex count = array != NULL ? CFArrayGetCount(array) : 0;

	for (CFIndex i = 0; i < count; i++) {
		CFStringRef string = CFArrayGetValueAtIndex(array, i);
		char text[256];

		if (CFGetTypeID(string) == CFStringGetTypeID() &&
		    CFStringGetCString(string, text, sizeof(text), kCFStringEncodingUTF8) && strcmp(text, want) == 0) {
			return true;
		}
	}
	return false;
}

static bool
array_has_class(CFArrayRef array)
{
	CFIndex count = array != NULL ? CFArrayGetCount(array) : 0;

	for (CFIndex i = 0; i < count; i++) {
		CFStringRef string = CFArrayGetValueAtIndex(array, i);
		char text[256];

		if (CFGetTypeID(string) == CFStringGetTypeID() &&
		    CFStringGetCString(string, text, sizeof(text), kCFStringEncodingUTF8) && objc_getClass(text) != NULL) {
			return true;
		}
	}
	return false;
}

static CFArrayRef
filter_array(CFDictionaryRef filter, const char *key)
{
	CFStringRef name = CFStringCreateWithCString(NULL, key, kCFStringEncodingUTF8);
	CFArrayRef array = NULL;

	if (name != NULL) {
		CFTypeRef value = CFDictionaryGetValue(filter, name);

		if (value != NULL && CFGetTypeID(value) == CFArrayGetTypeID()) {
			array = value;
		}
		CFRelease(name);
	}
	return array;
}

/* Whether the list at `path` names this program. */
static bool
wanted_here(const char *path, const char *name, const char *identifier)
{
	CFDictionaryRef plist, filter;
	CFArrayRef bundles, executables, classes;
	CFStringRef mode_key, filter_key;
	CFDataRef data;
	CFTypeRef mode;
	bool all, hits[3], wanted;
	int fd, used = 0;
	uint8_t buffer[65536];
	ssize_t n;

	fd = open(path, O_RDONLY);
	n = fd >= 0 ? read(fd, buffer, sizeof(buffer)) : -1;
	if (fd >= 0) {
		close(fd);
	}
	if (n <= 0) {
		return false;
	}
	data = CFDataCreate(NULL, buffer, (CFIndex)n);
	if (data == NULL) {
		return false;
	}
	plist = (CFDictionaryRef)CFPropertyListCreateWithData(NULL, data, kCFPropertyListImmutable, NULL, NULL);
	CFRelease(data);
	if (plist == NULL || CFGetTypeID(plist) != CFDictionaryGetTypeID()) {
		if (plist != NULL) {
			CFRelease(plist);
		}
		say("hakios: tweaks: %s is not a property list\n", path);
		return false;
	}
	filter_key = CFSTR("Filter");
	filter = CFDictionaryGetValue(plist, filter_key);
	if (filter == NULL || CFGetTypeID(filter) != CFDictionaryGetTypeID()) {
		CFRelease(plist);                       /* no Filter: it belongs everywhere */
		return true;
	}
	bundles = filter_array(filter, "Bundles");
	executables = filter_array(filter, "Executables");
	classes = filter_array(filter, "Classes");
	hits[0] = bundles != NULL && identifier != NULL && array_has(bundles, identifier);
	hits[1] = executables != NULL && name != NULL && array_has(executables, name);
	hits[2] = classes != NULL && array_has_class(classes);
	/* Mode "Any" means every kind that is given has to match; by default one is enough. */
	mode_key = CFSTR("Mode");
	mode = CFDictionaryGetValue(filter, mode_key);
	all = mode != NULL && CFGetTypeID(mode) == CFStringGetTypeID() &&
	    CFStringCompare(mode, CFSTR("Any"), 0) == kCFCompareEqualTo;
	used = (bundles != NULL) + (executables != NULL) + (classes != NULL);
	if (used == 0) {
		wanted = true;
	} else if (all) {
		wanted = (bundles == NULL || hits[0]) && (executables == NULL || hits[1]) && (classes == NULL || hits[2]);
	} else {
		wanted = hits[0] || hits[1] || hits[2];
	}
	CFRelease(plist);
	return wanted;
}

static void
load_the_tweaks(void)
{
	char identifier[256];
	const char *name = executable_name();
	const char *who = bundle_identifier(identifier, sizeof(identifier)) ? identifier : NULL;
	int opened = 0, tried = 0;

	for (unsigned d = 0; d < sizeof(tweak_dirs) / sizeof(tweak_dirs[0]); d++) {
		const char *where = tweak_dirs[d];
		struct dirent *entry;
		struct stat st;
		DIR *dir;

		/* the second is usually a link to the first: then it is the same directory, done already */
		if (d > 0 && lstat(where, &st) == 0 && S_ISLNK(st.st_mode)) {
			continue;
		}
		dir = opendir(where);
		if (dir == NULL) {
			continue;                       /* no prefix, or no tweaks in it */
		}
		while ((entry = readdir(dir)) != NULL) {
			char plist[1024], dylib[1024];
			size_t length = strlen(entry->d_name);

			if (length < 7 || strcmp(entry->d_name + length - 6, ".plist") != 0) {
				continue;
			}
			snprintf(plist, sizeof(plist), "%s/%s", where, entry->d_name);
			snprintf(dylib, sizeof(dylib), "%s/%.*s.dylib", where, (int)(length - 6), entry->d_name);
			if (!wanted_here(plist, name, who)) {
				continue;
			}
			tried++;
			if (dlopen(dylib, RTLD_NOW | RTLD_GLOBAL) != NULL) {
				opened++;
				say("hakios: tweaks: %s\n", dylib);
			} else {
				say("hakios: tweaks: %s: %s\n", dylib, dlerror());
			}
		}
		closedir(dir);
	}
	if (tried > 0) {
		say("hakios: tweaks: %s (%s): %d of %d opened\n", name != NULL ? name : "?",
		    who != NULL ? who : "no bundle", opened, tried);
	}
}

/*
 * Settings -> Privacy & Security hides the "Location Services" row when CommCenter is absent:
 * -[PUIPrivacyController refreshLocationServicesAvailable] queries CoreTelephonyClient
 * getSubscriptionInfoWithError: for the carrier LocationServicesAvailable override, and returns
 * early on error without setting _cachedLocationServicesAvailableValue to @YES. When Preferences
 * loads PrivacySettingsUI, preserve the stock call and fall back to @YES only if it left the
 * cached value nil.
 */
static void (*orig_refresh_location_services)(id, SEL);
static bool privacy_loc_hooked;

static void
hakios_refresh_location_services_available(id self, SEL _cmd)
{
	SEL get_sel = sel_getUid("_cachedLocationServicesAvailableValue");
	SEL set_sel = sel_getUid("set_cachedLocationServicesAvailableValue:");

	if (orig_refresh_location_services != NULL) {
		orig_refresh_location_services(self, _cmd);
	}
	if (((id (*)(id, SEL))objc_msgSend)(self, get_sel) == nil) {
		((void (*)(id, SEL, id))objc_msgSend)(self, set_sel, (id)kCFBooleanTrue);
		say("hakios: privacy: PUIPrivacyController fallback -> LocationServicesAvailable=YES\n");
	}
}

static void
privacy_loc_try_hook(const struct mach_header *mh, intptr_t slide)
{
	Class cls;
	Method m;

	(void)mh;
	(void)slide;
	if (privacy_loc_hooked) {
		return;
	}
	cls = objc_getClass("PUIPrivacyController");
	if (cls == Nil) {
		return;
	}
	m = class_getInstanceMethod(cls, sel_getUid("refreshLocationServicesAvailable"));
	if (m == NULL) {
		return;
	}
	privacy_loc_hooked = true;
	orig_refresh_location_services =
	    (void (*)(id, SEL))method_setImplementation(m, (IMP)hakios_refresh_location_services_available);
	say("hakios: privacy: hooked -[PUIPrivacyController refreshLocationServicesAvailable]\n");
}

/*
 * Settings -> General -> iPhone Storage / About reads the root volume ("/", md0 = ~2.55 GB)
 * or IOMedia whole-disk capacity instead of our separate HFSX /private/var data volume.
 * When Preferences is running and /private/var is a real persistent volume (> 4 GiB),
 * report live statfs("/private/var") + statfs("/") capacity in STStorageDiskMonitor /
 * STStorageSpace and MGCopyAnswer("DiskUsage").
 */
struct hakios_disk_stats {
	uint64_t root_total;
	uint64_t root_used;
	uint64_t root_avail;
	uint64_t var_total;
	uint64_t var_free;
	uint64_t var_avail;
	uint64_t combined_total;
	uint64_t combined_used;
};

static bool
hakios_read_disk_stats(struct hakios_disk_stats *out)
{
	struct statfs root_sf, var_sf;

	if (statfs("/private/var", &var_sf) != 0) {
		return false;
	}
	out->var_total = (uint64_t)var_sf.f_blocks * (uint64_t)var_sf.f_bsize;
	out->var_free = (uint64_t)var_sf.f_bfree * (uint64_t)var_sf.f_bsize;
	out->var_avail = (uint64_t)var_sf.f_bavail * (uint64_t)var_sf.f_bsize;
	if (out->var_total <= (4ULL << 30)) {
		return false;
	}
	if (statfs("/", &root_sf) == 0) {
		out->root_total = (uint64_t)root_sf.f_blocks * (uint64_t)root_sf.f_bsize;
		out->root_avail = (uint64_t)root_sf.f_bavail * (uint64_t)root_sf.f_bsize;
		out->root_used = out->root_total >= out->root_avail ? out->root_total - out->root_avail : 0;
	} else {
		out->root_total = 0;
		out->root_avail = 0;
		out->root_used = 0;
	}
	out->combined_total = out->var_total + out->root_total;
	out->combined_used = (out->var_total >= out->var_free ? out->var_total - out->var_free : 0) + out->root_used;
	if (out->combined_used > out->combined_total) {
		out->combined_used = out->combined_total;
	}
	return true;
}

static bool is_preferences_proc;
static bool storage_hooked;
static long long (*orig_disk_device_size)(id, SEL);
static long long (*orig_space_total_bytes)(id, SEL);
static long long (*orig_space_free_bytes)(id, SEL);
static long long (*orig_space_avail_bytes)(id, SEL);
static long long (*orig_space_used_bytes)(id, SEL);
static bool (*orig_space_low)(id, SEL);
static bool (*orig_space_very_low)(id, SEL);

static long long
hakios_disk_device_size(id self, SEL _cmd)
{
	struct hakios_disk_stats ds;
	long long orig = orig_disk_device_size != NULL ? orig_disk_device_size(self, _cmd) : 0;

	if (hakios_read_disk_stats(&ds) && (orig <= 0 || (uint64_t)orig < ds.var_total)) {
		return (long long)ds.combined_total;
	}
	return orig;
}

static long long
hakios_space_total_bytes(id self, SEL _cmd)
{
	struct hakios_disk_stats ds;
	long long orig = orig_space_total_bytes != NULL ? orig_space_total_bytes(self, _cmd) : 0;

	if (hakios_read_disk_stats(&ds) && (orig <= 0 || (uint64_t)orig < ds.var_total)) {
		return (long long)ds.combined_total;
	}
	return orig;
}

static long long
hakios_space_free_bytes(id self, SEL _cmd)
{
	struct hakios_disk_stats ds;
	long long orig = orig_space_free_bytes != NULL ? orig_space_free_bytes(self, _cmd) : 0;

	if (hakios_read_disk_stats(&ds)) {
		return (long long)ds.var_free;
	}
	return orig;
}

static long long
hakios_space_avail_bytes(id self, SEL _cmd)
{
	struct hakios_disk_stats ds;
	long long orig = orig_space_avail_bytes != NULL ? orig_space_avail_bytes(self, _cmd) : 0;

	if (hakios_read_disk_stats(&ds)) {
		return (long long)ds.var_avail;
	}
	return orig;
}

static long long
hakios_space_used_bytes(id self, SEL _cmd)
{
	struct hakios_disk_stats ds;
	long long orig = orig_space_used_bytes != NULL ? orig_space_used_bytes(self, _cmd) : 0;

	if (hakios_read_disk_stats(&ds)) {
		return (long long)ds.combined_used;
	}
	return orig;
}

static bool
hakios_space_is_low(id self, SEL _cmd)
{
	struct hakios_disk_stats ds;

	if (hakios_read_disk_stats(&ds) && ds.var_avail > (2ULL << 30)) {
		return false;
	}
	return orig_space_low != NULL ? orig_space_low(self, _cmd) : false;
}

static bool
hakios_space_is_very_low(id self, SEL _cmd)
{
	struct hakios_disk_stats ds;

	if (hakios_read_disk_stats(&ds) && ds.var_avail > (1ULL << 30)) {
		return false;
	}
	return orig_space_very_low != NULL ? orig_space_very_low(self, _cmd) : false;
}

static void
storage_try_hook(const struct mach_header *mh, intptr_t slide)
{
	Class mon, spc;
	Method m;

	(void)mh;
	(void)slide;
	if (storage_hooked) {
		return;
	}
	mon = objc_getClass("STStorageDiskMonitor");
	spc = objc_getClass("STStorageSpace");
	if (mon == Nil || spc == Nil) {
		return;
	}
	storage_hooked = true;
	if ((m = class_getInstanceMethod(mon, sel_getUid("deviceSize"))) != NULL) {
		orig_disk_device_size = (long long (*)(id, SEL))method_setImplementation(m, (IMP)hakios_disk_device_size);
	}
	if ((m = class_getInstanceMethod(spc, sel_getUid("totalBytes"))) != NULL) {
		orig_space_total_bytes = (long long (*)(id, SEL))method_setImplementation(m, (IMP)hakios_space_total_bytes);
	}
	if ((m = class_getInstanceMethod(spc, sel_getUid("freeBytes"))) != NULL) {
		orig_space_free_bytes = (long long (*)(id, SEL))method_setImplementation(m, (IMP)hakios_space_free_bytes);
	}
	if ((m = class_getInstanceMethod(spc, sel_getUid("availableBytes"))) != NULL) {
		orig_space_avail_bytes = (long long (*)(id, SEL))method_setImplementation(m, (IMP)hakios_space_avail_bytes);
	}
	if ((m = class_getInstanceMethod(spc, sel_getUid("usedBytes"))) != NULL) {
		orig_space_used_bytes = (long long (*)(id, SEL))method_setImplementation(m, (IMP)hakios_space_used_bytes);
	}
	if ((m = class_getInstanceMethod(spc, sel_getUid("isLowSpace"))) != NULL) {
		orig_space_low = (bool (*)(id, SEL))method_setImplementation(m, (IMP)hakios_space_is_low);
	}
	if ((m = class_getInstanceMethod(spc, sel_getUid("isVeryLowSpace"))) != NULL) {
		orig_space_very_low = (bool (*)(id, SEL))method_setImplementation(m, (IMP)hakios_space_is_very_low);
	}
	say("hakios: storage: hooked STStorageDiskMonitor + STStorageSpace -> live /private/var statfs\n");
}

extern CFTypeRef MGCopyAnswer(CFStringRef key);

static void
dict_set_u64(CFMutableDictionaryRef dict, CFStringRef key, uint64_t val)
{
	int64_t s = (int64_t)val;
	CFNumberRef num = CFNumberCreate(NULL, kCFNumberSInt64Type, &s);
	if (num != NULL) {
		CFDictionarySetValue(dict, key, num);
		CFRelease(num);
	}
}

static CFTypeRef
hakios_MGCopyAnswer(CFStringRef key)
{
	CFTypeRef orig = MGCopyAnswer(key);
	struct hakios_disk_stats ds;

	if (!is_preferences_proc || key == NULL || CFGetTypeID(key) != CFStringGetTypeID() ||
	    CFStringCompare(key, CFSTR("DiskUsage"), 0) != kCFCompareEqualTo) {
		return orig;
	}
	if (!hakios_read_disk_stats(&ds)) {
		return orig;
	}
	CFMutableDictionaryRef mut = (orig != NULL && CFGetTypeID(orig) == CFDictionaryGetTypeID())
	    ? CFDictionaryCreateMutableCopy(NULL, 0, (CFDictionaryRef)orig)
	    : CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	if (mut == NULL) {
		return orig;
	}
	dict_set_u64(mut, CFSTR("TotalDiskCapacity"), ds.combined_total);
	dict_set_u64(mut, CFSTR("TotalSystemCapacity"), ds.root_total);
	dict_set_u64(mut, CFSTR("TotalSystemAvailable"), ds.root_avail);
	dict_set_u64(mut, CFSTR("TotalDataCapacity"), ds.var_total);
	dict_set_u64(mut, CFSTR("TotalDataAvailable"), ds.var_avail);
	dict_set_u64(mut, CFSTR("AmountDataReserved"), 0);
	dict_set_u64(mut, CFSTR("AmountDataAvailable"), ds.var_avail);
	if (orig != NULL) {
		CFRelease(orig);
	}
	return mut;
}

static const struct {
	const void *replacement;
	const void *replacee;
} mg_interpose __attribute__((used, section("__DATA,__interpose"))) = {
	(const void *)hakios_MGCopyAnswer,
	(const void *)MGCopyAnswer,
};

static void
preferences_dyld_hook(const struct mach_header *mh, intptr_t slide)
{
	privacy_loc_try_hook(mh, slide);
	storage_try_hook(mh, slide);
}

__attribute__((constructor))
static void
hakios_tweaks_init(void)
{
	static bool done;
	const char *name;

	if (done) {
		return;
	}
	done = true;
	load_the_tweaks();
	name = executable_name();
	if (name != NULL && strcmp(name, "Preferences") == 0) {
		is_preferences_proc = true;
		preferences_dyld_hook(NULL, 0);
		if (!privacy_loc_hooked || !storage_hooked) {
			_dyld_register_func_for_add_image(preferences_dyld_hook);
		}
	}
}
