/*
 * The program launchd starts for every resident service: it runs the service as a child and stays its parent.
 *
 * macOS asks for permissions (screen recording, files, ...) in the name of the process launchd started, and everything
 * below that process inherits the name. Started directly, that process is a Python whose path and signature change with
 * each Python release, so each release asks for every permission again. This program depends on no release, and its
 * signature changes only when this file does. It has to stay the parent: `exec` would hand the name to the Python.
 *
 * Built by `platform build` (build/build.py). Changing this file means every machine grants its permissions once more.
 */
#include <errno.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

static const int FORWARDED_SIGNALS[] = {SIGTERM, SIGINT, SIGHUP, SIGQUIT, SIGUSR1, SIGUSR2};
static const size_t FORWARDED_SIGNAL_COUNT = sizeof(FORWARDED_SIGNALS) / sizeof(FORWARDED_SIGNALS[0]);
static const int EXIT_CANNOT_START = 127;
static const int EXIT_SIGNAL_BASE = 128;

static volatile sig_atomic_t child_pid = 0;

static void forward_signal(int signal_number) {
    if (child_pid > 0) {
        kill(child_pid, signal_number);
    }
}

int main(int argument_count, char **arguments) {
    if (argument_count < 2) {
        fprintf(stderr, "usage: %s <program> [argument...]\n", arguments[0]);
        return EXIT_CANNOT_START;
    }

    /* A signal arriving before the child's id is known would be lost, so they wait until it is. */
    sigset_t forwarded, original;
    sigemptyset(&forwarded);
    for (size_t index = 0; index < FORWARDED_SIGNAL_COUNT; index++) {
        sigaddset(&forwarded, FORWARDED_SIGNALS[index]);
    }
    sigprocmask(SIG_BLOCK, &forwarded, &original);

    struct sigaction action;
    memset(&action, 0, sizeof(action));
    action.sa_handler = forward_signal;
    action.sa_flags = SA_RESTART;
    sigemptyset(&action.sa_mask);
    for (size_t index = 0; index < FORWARDED_SIGNAL_COUNT; index++) {
        sigaction(FORWARDED_SIGNALS[index], &action, NULL);
    }

    posix_spawnattr_t attributes;
    posix_spawnattr_init(&attributes);
    posix_spawnattr_setsigmask(&attributes, &original);
    posix_spawnattr_setflags(&attributes, POSIX_SPAWN_SETSIGMASK);

    pid_t spawned_pid = 0;
    int spawn_error = posix_spawnp(&spawned_pid, arguments[1], NULL, &attributes, &arguments[1], environ);
    posix_spawnattr_destroy(&attributes);
    if (spawn_error != 0) {
        fprintf(stderr, "%s: cannot start %s: %s\n", arguments[0], arguments[1], strerror(spawn_error));
        return EXIT_CANNOT_START;
    }
    child_pid = spawned_pid;
    sigprocmask(SIG_SETMASK, &original, NULL);

    int status = 0;
    while (waitpid(spawned_pid, &status, 0) < 0) {
        if (errno != EINTR) {
            fprintf(stderr, "%s: lost %s: %s\n", arguments[0], arguments[1], strerror(errno));
            return EXIT_CANNOT_START;
        }
    }
    if (WIFEXITED(status)) {
        return WEXITSTATUS(status);
    }

    /* launchd tells a killed service from a failed one, and this keeps what it sees the same as without this program. */
    int child_signal = WTERMSIG(status);
    signal(child_signal, SIG_DFL);
    sigset_t only_child_signal;
    sigemptyset(&only_child_signal);
    sigaddset(&only_child_signal, child_signal);
    sigprocmask(SIG_UNBLOCK, &only_child_signal, NULL);
    raise(child_signal);
    return EXIT_SIGNAL_BASE + child_signal;
}
