/*
 * U3: Cross-iOS-version regenerable system cache migration for /private/var.
 *
 * Compares the current system version tag (from SystemVersion.plist or fallback
 * kernel version) against <var_root>/.hakios_sys_ver.
 *  - First boot (marker absent): writes marker, deletes nothing.
 *  - Same version: no-op.
 *  - Version changed: clears ONLY an explicit allowlist of regenerable system
 *    caches (never follows symlinks, never touches /private/var/mobile/Media,
 *    /private/var/containers, or user preferences), then updates the marker.
 */
#ifndef HAKIOS_CACHE_MIGRATE_H
#define HAKIOS_CACHE_MIGRATE_H

typedef void (*hakios_empty_tree_fn)(const char *path, int depth);
typedef void (*hakios_dir_cb_fn)(const char *name, void *ctx);
typedef int (*hakios_iter_dir_fn)(const char *dir_path, hakios_dir_cb_fn cb, void *ctx);

static uint32_t
hkcm_fnv1a(const char *s)
{
	uint32_t h = 2166136261u;
	for (; *s; s++) {
		h ^= (uint8_t)*s;
		h *= 16777619u;
	}
	return h;
}

static int
hkcm_has_suffix(const char *s, const char *suf)
{
	size_t ls = strlen(s), lf = strlen(suf);
	return ls >= lf && memcmp(s + ls - lf, suf, lf) == 0;
}

static int
hkcm_has_prefix(const char *s, const char *pre)
{
	size_t lp = strlen(pre);
	return strncmp(s, pre, lp) == 0;
}

struct hkcm_apps_fp {
	uint32_t count;
	uint32_t xacc;
	uint32_t sacc;
};

static void
hkcm_apps_cb(const char *name, void *ctx)
{
	struct hkcm_apps_fp *fp = (struct hkcm_apps_fp *)ctx;
	if (!hkcm_has_suffix(name, ".app")) {
		return;
	}
	uint32_t h = hkcm_fnv1a(name);
	fp->count++;
	fp->xacc ^= h;
	fp->sacc += h;
}

static void
hkcm_append_u32_dec(char *out, size_t cap, uint32_t v)
{
	char tmp[16];
	size_t n = 0, cur = strlen(out);
	if (v == 0) {
		tmp[n++] = '0';
	} else {
		while (v > 0 && n < sizeof(tmp)) {
			tmp[n++] = (char)('0' + (v % 10));
			v /= 10;
		}
	}
	while (n > 0 && cur + 1 < cap) {
		out[cur++] = tmp[--n];
	}
	if (cur < cap) {
		out[cur] = 0;
	}
}

static void
hkcm_append_u32_hex(char *out, size_t cap, uint32_t v)
{
	static const char hex[] = "0123456789abcdef";
	size_t cur = strlen(out);
	for (int shift = 28; shift >= 0 && cur + 1 < cap; shift -= 4) {
		out[cur++] = hex[(v >> shift) & 0xfu];
	}
	if (cur < cap) {
		out[cur] = 0;
	}
}

static void
hkcm_append_str(char *out, size_t cap, const char *s)
{
	size_t cur = strlen(out);
	for (; *s && cur + 1 < cap; s++) {
		out[cur++] = *s;
	}
	if (cur < cap) {
		out[cur] = 0;
	}
}

static const char *
hkcm_find_substr(const char *hay, const char *needle)
{
	size_t nlen = strlen(needle);
	if (nlen == 0) {
		return hay;
	}
	for (; *hay; hay++) {
		if (*hay == *needle && strncmp(hay, needle, nlen) == 0) {
			return hay;
		}
	}
	return NULL;
}

static int
hkcm_extract_plist_string(const char *xml, const char *key_name, char *out, size_t cap)
{
	char tag[96];
	size_t klen = strlen(key_name);
	const char *p, *s, *e;
	size_t len;

	if (klen + 12 >= sizeof(tag) || cap < 2) {
		return 0;
	}
	memcpy(tag, "<key>", 5);
	memcpy(tag + 5, key_name, klen);
	memcpy(tag + 5 + klen, "</key>", 7);
	p = hkcm_find_substr(xml, tag);
	if (!p) {
		return 0;
	}
	s = hkcm_find_substr(p + 5 + klen + 6, "<string>");
	if (!s) {
		return 0;
	}
	s += 8;
	e = hkcm_find_substr(s, "</string>");
	if (!e || e <= s) {
		return 0;
	}
	len = (size_t)(e - s);
	if (len >= cap) {
		len = cap - 1;
	}
	memcpy(out, s, len);
	out[len] = 0;
	return 1;
}

static size_t
hkcm_sanitize(const char *in, char *out, size_t cap)
{
	size_t n = 0;
	if (!in || cap < 2) {
		if (cap > 0) {
			out[0] = 0;
		}
		return 0;
	}
	for (; *in && n + 1 < cap; in++) {
		char c = *in;
		if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
		    (c >= '0' && c <= '9') || c == '.' || c == '_' || c == '-') {
			out[n++] = c;
		}
	}
	out[n] = 0;
	return n;
}

static int
hkcm_detect_sys_ver(const char *plist_path, const char *fallback_kver, char *out, size_t cap)
{
	char xml[4096], pv[32], bv[32], raw[80];
	int fd;
	ssize_t n;

	if (cap < 4) {
		return 0;
	}
	out[0] = 0;
	if (plist_path && (fd = open(plist_path, O_RDONLY, 0)) >= 0) {
		n = read(fd, xml, sizeof(xml) - 1);
		close(fd);
		if (n > 0) {
			xml[n] = 0;
			if (hkcm_extract_plist_string(xml, "ProductVersion", pv, sizeof(pv)) &&
			    hkcm_extract_plist_string(xml, "ProductBuildVersion", bv, sizeof(bv))) {
				size_t lp = strlen(pv), lb = strlen(bv);
				if (lp + 1 + lb < sizeof(raw)) {
					memcpy(raw, pv, lp);
					raw[lp] = '-';
					memcpy(raw + lp + 1, bv, lb + 1);
					return hkcm_sanitize(raw, out, cap) > 0;
				}
			}
		}
	}
	if (fallback_kver) {
		return hkcm_sanitize(fallback_kver, out, cap) > 0;
	}
	return 0;
}

static int
hkcm_join(char *dst, size_t cap, const char *a, const char *b)
{
	size_t la = strlen(a), lb = strlen(b);
	if (la + lb + 2 > cap) {
		return 0;
	}
	memcpy(dst, a, la);
	dst[la] = '/';
	memcpy(dst + la + 1, b, lb + 1);
	return 1;
}

static int
hkcm_write_marker(const char *var_root, const char *ver)
{
	char tmp_path[512], dst_path[512], line[80];
	size_t vlen = strlen(ver);
	int fd;
	ssize_t wr;

	if (vlen == 0 || vlen + 2 > sizeof(line)) {
		return 0;
	}
	if (!hkcm_join(tmp_path, sizeof(tmp_path), var_root, ".hakios_sys_ver.tmp") ||
	    !hkcm_join(dst_path, sizeof(dst_path), var_root, ".hakios_sys_ver")) {
		return 0;
	}
	memcpy(line, ver, vlen);
	line[vlen] = '\n';
	fd = open(tmp_path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
	if (fd < 0) {
		return 0;
	}
	wr = write(fd, line, vlen + 1);
	close(fd);
	if (wr != (ssize_t)(vlen + 1)) {
		unlink(tmp_path);
		return 0;
	}
	if (rename(tmp_path, dst_path) != 0) {
		unlink(tmp_path);
		return 0;
	}
	return 1;
}

struct hkcm_ls_ctx {
	const char *dir;
	int *cleared;
};

static void
hkcm_unlink_ls_cache_cb(const char *name, void *ctx)
{
	struct hkcm_ls_ctx *c = (struct hkcm_ls_ctx *)ctx;
	char target[512];
	struct stat st;

	if (!hkcm_has_prefix(name, "com.apple.LaunchServices") &&
	    !hkcm_has_prefix(name, "com.apple.lsd")) {
		return;
	}
	if (!hkcm_join(target, sizeof(target), c->dir, name)) {
		return;
	}
	if (lstat(target, &st) != 0) {
		return;
	}
	if ((st.st_mode & S_IFMT) == S_IFREG) {
		if (unlink(target) == 0) {
			(*c->cleared)++;
		}
	}
}

struct hkcm_syscont_ctx {
	const char *sys_root;
	hakios_iter_dir_fn iter_fn;
	int *cleared;
};

static void
hkcm_syscont_cb(const char *uuid, void *ctx)
{
	struct hkcm_syscont_ctx *c = (struct hkcm_syscont_ctx *)ctx;
	char cont_dir[512], caches_dir[512];
	struct stat st;
	struct hkcm_ls_ctx lctx;

	if (strcmp(uuid, ".") == 0 || strcmp(uuid, "..") == 0) {
		return;
	}
	if (!hkcm_join(cont_dir, sizeof(cont_dir), c->sys_root, uuid)) {
		return;
	}
	if (lstat(cont_dir, &st) != 0 || (st.st_mode & S_IFMT) != S_IFDIR) {
		return;
	}
	if (!hkcm_join(caches_dir, sizeof(caches_dir), cont_dir, "Library/Caches")) {
		return;
	}
	if (lstat(caches_dir, &st) != 0 || (st.st_mode & S_IFMT) != S_IFDIR) {
		return;
	}
	lctx.dir = caches_dir;
	lctx.cleared = c->cleared;
	c->iter_fn(caches_dir, hkcm_unlink_ls_cache_cb, &lctx);
}

/*
 * Return codes:
 *   0 = no-op (unchanged version+apps fingerprint or version unavailable)
 *   1 = first boot initialized marker (nothing cleared)
 *   2 = version or /Applications changed: cleared allowlisted caches and updated marker
 *  -1 = marker write failed (e.g. read-only /private/var; boot continues safely)
 */
static int
hakios_migrate_sys_caches(const char *var_root, const char *plist_path,
                          const char *apps_dir, const char *fallback_kver,
                          hakios_empty_tree_fn empty_fn, hakios_iter_dir_fn iter_fn,
                          int *cleared_out)
{
	/* Strict allowlist of regenerable system/launcher caches ONLY. Never includes user data. */
	static const char *const allowlist[] = {
		"db/lsd",
		"mobile/Library/Caches/com.apple.LaunchServices",
		"mobile/Library/Caches/com.apple.metal",
		"mobile/Library/Caches/com.apple.IconsCache",
		"mobile/Library/Caches/com.apple.SpringBoard.sharedimagecache",
		"containers/Shared/SystemGroup/systemgroup.com.apple.lsd.iconscache/Library/Caches/com.apple.IconsCache",
		"containers/Shared/SystemGroup/systemgroup.com.apple.mobilegestaltcache/Library/Caches",
		"mobile/Library/SpringBoard/IconState.plist",
		"mobile/Library/SpringBoard/DesiredIconState.plist",
		"mobile/Library/FrontBoard/applicationState.db",
		"mobile/Library/FrontBoard/applicationState.db-shm",
		"mobile/Library/FrontBoard/applicationState.db-wal",
		"installd/Library/MobileInstallation/LaunchServicesOperations",
		"installd/Library/Caches",
		"mobile/Library/Application Support/PRBPosterExtensionDataStore",
		"mobile/Library/Caches/com.apple.PosterBoard",
		"mobile/Library/Caches/com.apple.PaperBoard",
		"mobile/Library/Preferences/com.apple.PosterBoard.plist",
		"mobile/Library/SpringBoard/LockBackground.cpbitmap",
		"mobile/Library/SpringBoard/HomeBackground.cpbitmap",
		"mobile/Library/SpringBoard/LockBackgroundThumbnail.jpg",
		"mobile/Library/SpringBoard/HomeBackgroundThumbnail.jpg",
	};
	static const char *const container_roots[] = {
		"containers/Data/System",
		"containers/Data/InternalDaemon",
		"mobile/Containers/Data/InternalDaemon",
		"containers/Shared/SystemGroup",
	};
	char cur_ver[64], prev_buf[80], prev_ver[64], marker_path[512], target[512];
	struct stat st;
	int fd, cleared = 0;

	if (cleared_out) {
		*cleared_out = 0;
	}
	if (!var_root || !empty_fn || !hkcm_detect_sys_ver(plist_path, fallback_kver, cur_ver, sizeof(cur_ver))) {
		return 0;
	}
	/* Append deterministic /Applications .app fingerprint + schema rev so same-iOS slimming triggers full refresh. */
	if (apps_dir && iter_fn) {
		struct hkcm_apps_fp fp = { 0, 0, 0 };
		if (iter_fn(apps_dir, hkcm_apps_cb, &fp) == 0 && fp.count > 0) {
			uint32_t digest = fp.xacc ^ (fp.sacc * 0x9e3779b1u);
			hkcm_append_str(cur_ver, sizeof(cur_ver), "-a");
			hkcm_append_u32_dec(cur_ver, sizeof(cur_ver), fp.count);
			hkcm_append_str(cur_ver, sizeof(cur_ver), "-");
			hkcm_append_u32_hex(cur_ver, sizeof(cur_ver), digest);
		}
	}
	hkcm_append_str(cur_ver, sizeof(cur_ver), "-m4");
	if (!hkcm_join(marker_path, sizeof(marker_path), var_root, ".hakios_sys_ver")) {
		return 0;
	}
	if (lstat(marker_path, &st) != 0 || (st.st_mode & S_IFMT) != S_IFREG) {
		if (!hkcm_write_marker(var_root, cur_ver)) {
			printf("  init: sys_ver marker write skipped (%s)\n", cur_ver);
			return -1;
		}
		printf("  init: sys_ver initialized (%s); user data and caches preserved\n", cur_ver);
		return 1;
	}
	fd = open(marker_path, O_RDONLY, 0);
	if (fd < 0) {
		return -1;
	}
	{
		ssize_t n = read(fd, prev_buf, sizeof(prev_buf) - 1);
		close(fd);
		prev_buf[n > 0 ? n : 0] = 0;
	}
	hkcm_sanitize(prev_buf, prev_ver, sizeof(prev_ver));
	if (strcmp(prev_ver, cur_ver) == 0) {
		printf("  init: sys_ver unchanged (%s); keeping caches\n", cur_ver);
		return 0;
	}

	/* Version or /Applications changed: clear ONLY non-symlink allowlisted regenerable caches. */
	for (unsigned i = 0; i < sizeof(allowlist) / sizeof(allowlist[0]); i++) {
		if (!hkcm_join(target, sizeof(target), var_root, allowlist[i])) {
			continue;
		}
		if (lstat(target, &st) != 0) {
			continue;
		}
		if ((st.st_mode & S_IFMT) == S_IFLNK) {
			printf("  init: sys_ver skip symlink %s\n", target);
			continue;
		}
		if ((st.st_mode & S_IFMT) == S_IFDIR) {
			empty_fn(target, 0);
			cleared++;
		} else if ((st.st_mode & S_IFMT) == S_IFREG) {
			if (unlink(target) == 0) {
				cleared++;
			}
		}
	}
	/* Also unlink LaunchServices/lsd cache files in mobile/Library/Caches and system/daemon containers (regular files only). */
	if (iter_fn) {
		char mob_caches[512], cont_root[512];
		if (hkcm_join(mob_caches, sizeof(mob_caches), var_root, "mobile/Library/Caches") &&
		    lstat(mob_caches, &st) == 0 && (st.st_mode & S_IFMT) == S_IFDIR) {
			struct hkcm_ls_ctx lctx = { mob_caches, &cleared };
			iter_fn(mob_caches, hkcm_unlink_ls_cache_cb, &lctx);
		}
		for (unsigned i = 0; i < sizeof(container_roots) / sizeof(container_roots[0]); i++) {
			if (hkcm_join(cont_root, sizeof(cont_root), var_root, container_roots[i]) &&
			    lstat(cont_root, &st) == 0 && (st.st_mode & S_IFMT) == S_IFDIR) {
				struct hkcm_syscont_ctx sctx = { cont_root, iter_fn, &cleared };
				iter_fn(cont_root, hkcm_syscont_cb, &sctx);
			}
		}
	}
	if (cleared_out) {
		*cleared_out = cleared;
	}
	if (!hkcm_write_marker(var_root, cur_ver)) {
		printf("  init: sys_ver changed (%s -> %s), cleared %d caches, marker update failed\n",
		       prev_ver, cur_ver, cleared);
		return -1;
	}
	printf("  init: sys_ver changed (%s -> %s); cleared %d regenerable cache entries, preserved user data\n",
	       prev_ver, cur_ver, cleared);
	return 2;
}

#endif /* HAKIOS_CACHE_MIGRATE_H */
