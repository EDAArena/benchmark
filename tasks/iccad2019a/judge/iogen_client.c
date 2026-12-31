/* File interface to the case-local generator. Only bytes cross the socket. */
#include <endian.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

static ssize_t transfer(int input, int output) {
    char buffer[65536];
    ssize_t n, total = 0;
    while ((n = read(input, buffer, sizeof buffer)) > 0) {
        ssize_t offset = 0;
        while (offset < n) {
            ssize_t written = write(output, buffer + offset, n - offset);
            if (written <= 0)
                return -1;
            offset += written;
        }
        total += n;
    }
    return n < 0 ? -1 : total;
}

int main(int argc, char **argv) {
    if (argc != 4) {
        fputs("usage: iogen <input patterns> <output relations>\n", stderr);
        return 2;
    }
    char *end;
    long index = strtol(argv[1], &end, 10);
    if (*end || index < 1 || index > UINT8_MAX)
        return 2;
    uint8_t slot = (uint8_t)index;
    int input = open(argv[2], O_RDONLY);
    int connection = socket(AF_UNIX, SOCK_STREAM, 0);
    struct sockaddr_un address = {.sun_family = AF_UNIX, .sun_path = IOGEN_SOCKET};
    if (input < 0 || connection < 0 ||
        connect(connection, (struct sockaddr *)&address, sizeof address) != 0)
        return 1;

    if (write(connection, &slot, 1) != 1 || transfer(input, connection) < 0 ||
        shutdown(connection, SHUT_WR) != 0)
        return 1;
    close(input);

    uint64_t size;
    if (recv(connection, &size, sizeof size, MSG_WAITALL) != sizeof size) {
        fputs("iogen query failed\n", stderr);
        return 1;
    }
    int output = open(argv[3], O_CREAT | O_WRONLY | O_TRUNC, 0666);
    if (output < 0)
        return 1;
    ssize_t received = transfer(connection, output);
    if (close(output) != 0 || received < 0 || (uint64_t)received != be64toh(size))
        return 1;
    close(connection);
    return 0;
}
