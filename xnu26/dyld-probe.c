/* A normal dynamically linked program. Require libSystem in both generations. */
#include <spawn.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

#if defined(__arm64e__)
#define ARCH "ARM64E"
#else
#define ARCH "ARM64"
#endif

int
main(int argc, char **argv)
{
	static const char child[] = "IOS26_CHILD_" ARCH "_OK\n";
	static const char parent[] = "IOS26_DYLD_" ARCH "_OK\n";
	if (getpid() <= 1 || getpagesize() != 16384) {
		return 10;
	}
	if (argc == 2 && strcmp(argv[1], "child") == 0) {
		return getppid() > 1 && write(1, child, sizeof(child) - 1) == sizeof(child) - 1 ? 0 : 11;
	}
	if (argc != 1) {
		return 12;
	}
	posix_spawnattr_t attr;
	if (posix_spawnattr_init(&attr) != 0) {
		return 13;
	}
	char *args[] = { argv[0], "child", NULL };
	char *env[] = { NULL };
	pid_t pid;
	int status;
	int rc = posix_spawn(&pid, argv[0], NULL, &attr, args, env);
	int destroyed = posix_spawnattr_destroy(&attr);
	if (rc != 0) {
		return 14;
	}
	if (waitpid(pid, &status, 0) != pid || !WIFEXITED(status) || WEXITSTATUS(status) != 0) {
		return 15;
	}
	if (destroyed != 0) {
		return 16;
	}
	return write(1, parent, sizeof(parent) - 1) == sizeof(parent) - 1 ? 0 : 17;
}
