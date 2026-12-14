/* Diagnostic /redwood/sbin/init for the dual RAM disk QEMU test only. */
#include "mini.h"

static int
check_var(void)
{
	static const char tag[] = "IOS26_VAR_FROM_PID1\n";
	const char *path = "/private/var/probe";
	char buf[sizeof(tag)];
	struct stat before, after;

	if (stat("/private/var", &before) != 0 || (before.st_mode & S_IFMT) != S_IFDIR ||
	    mount("ramfs", "/private/var", 0, NULL) != 0 ||
	    stat("/private/var", &after) != 0 || after.st_dev == before.st_dev) {
		return -1;
	}
	int fd = open(path, O_CREAT | O_EXCL | O_WRONLY, 0600);
	if (fd < 0 || write(fd, tag, sizeof(tag) - 1) != sizeof(tag) - 1 || close(fd) != 0) {
		return -1;
	}
	fd = open(path, O_RDONLY, 0);
	if (fd < 0 || read(fd, buf, sizeof(buf)) != sizeof(tag) - 1 ||
	    memcmp(tag, buf, sizeof(tag) - 1) != 0 || close(fd) != 0) {
		return -1;
	}
	return 0;
}

int
main(int argc, char **argv, char **envp)
{
	struct stat system, tools;
	char *shell[] = { "/redwood/bin/qemu-init", NULL };
	const char *step = "stage0 handoff";

	if (getpid() == 1 && argc == 1 && !strcmp(argv[0], "/redwood/sbin/init") &&
	    stat("/", &system) == 0 && stat("/redwood", &tools) == 0 &&
	    system.st_dev != tools.st_dev) {
		printf("IOS26_STAGE0: /redwood/sbin/init pid 1\n");
		step = "ramfs";
		if (check_var() == 0) {
			printf("IOS26_STAGE0: /private/var fresh write and read OK\n");
			step = "exec shell";
			execve(shell[0], shell, envp);
		}
	}
	printf("IOS26_STAGE0 FAILED: %s errno %d\n", step, errno);
	reboot(0x08 /* RB_HALT */);
	return 1;
}
