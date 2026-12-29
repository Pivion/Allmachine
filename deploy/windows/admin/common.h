/* What the helper for administrator windows and its setup program share.
 *
 * Both run with administrator rights on a computer whose ordinary programs are
 * not trusted, although they run as the same user. So: no .NET (it loads code
 * that the user's environment names), no files or libraries from a folder the
 * user may write to, no environment variables, and nothing taken from the
 * user's part of the registry.
 */
#ifndef ALLMACHINE_ADMIN_COMMON
#define ALLMACHINE_ADMIN_COMMON
#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0A00
#define COBJMACROS
#include <windows.h>
#include <bcrypt.h>
#include <sddl.h>
#include <shellapi.h>
#include <shlobj.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <wchar.h>

#define TITLE L"Allmachine Admin Input" /* the folder, the task and the event source */
#define CONFIG L"dashboard.txt"
#define ORDINARY 0x2000 /* the rights of a program started without a question */
#define ELEVATED 0x3000 /* those of an administrator's */
#define KEY_BYTES 64

/* Windows 10 has these; the headers of older compilers do not name them. */
#ifndef BCRYPT_SHA256_ALG_HANDLE
#define BCRYPT_SHA256_ALG_HANDLE ((BCRYPT_ALG_HANDLE)0x00000041)
#endif
#ifndef BCRYPT_ECDSA_P256_ALG_HANDLE
#define BCRYPT_ECDSA_P256_ALG_HANDLE ((BCRYPT_ALG_HANDLE)0x000002e1)
#endif

/* Where Windows starts the program, see build.sh. Libraries come from Windows'
 * own folder only, and not from the one the program is in. This has to come
 * before the compiler's own start: its stack protection already loads
 * CRYPTSP.dll, and took one that lay beside the program. */
void WinMainCRTStartup(void);
__attribute__((no_stack_protector, used, noreturn)) void hardened_start(void) {
    if (!SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32) || !SetDllDirectoryW(L"")) ExitProcess(9);
    HeapSetInformation(NULL, HeapEnableTerminationOnCorruption, NULL, 0);
    WinMainCRTStartup();
    ExitProcess(9);
}

static FARPROC from_system(const wchar_t *library, const char *name) {
    HMODULE module = LoadLibraryExW(library, NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    return module ? GetProcAddress(module, name) : NULL;
}

/* How much a process may do, 0 when it cannot be told. */
static DWORD rights(HANDLE process) {
    HANDLE token;
    DWORD size, found = 0;
    union { TOKEN_MANDATORY_LABEL label; BYTE space[128]; } said;
    if (!OpenProcessToken(process, TOKEN_QUERY, &token)) return 0;
    if (GetTokenInformation(token, TokenIntegrityLevel, &said, sizeof said, &size)) {
        PSID sid = said.label.Label.Sid;
        found = *GetSidSubAuthority(sid, *GetSidSubAuthorityCount(sid) - 1);
    }
    CloseHandle(token);
    return found;
}

/* The account a process runs as. The caller gives room for the largest SID. */
static BOOL account(HANDLE process, BYTE sid[SECURITY_MAX_SID_SIZE]) {
    HANDLE token;
    DWORD size;
    union { TOKEN_USER user; BYTE space[256]; } said;
    BOOL good = FALSE;
    if (!OpenProcessToken(process, TOKEN_QUERY, &token)) return FALSE;
    if (GetTokenInformation(token, TokenUser, &said, sizeof said, &size))
        good = CopySid(SECURITY_MAX_SID_SIZE, sid, said.user.User.Sid);
    CloseHandle(token);
    return good;
}

/* C:\Program Files\Allmachine Admin Input, as Windows says and not as a variable does. */
static BOOL home(wchar_t path[MAX_PATH]) {
    PWSTR base = NULL;
    BOOL good = SHGetKnownFolderPath(&FOLDERID_ProgramFiles, 0, NULL, &base) == S_OK && wcslen(base) < 120;
    if (good) swprintf(path, MAX_PATH, L"%ls\\%ls", base, TITLE);
    CoTaskMemFree(base);
    return good;
}

static int nibble(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}

static BOOL unhex(const char *text, BYTE *out, size_t count) {
    for (size_t i = 0; i < count; i++) {
        int high = nibble(text[2 * i]), low = high < 0 ? -1 : nibble(text[2 * i + 1]);
        if (low < 0) return FALSE;
        out[i] = (BYTE)(high << 4 | low);
    }
    return TRUE;
}

/* Letters, digits, dot, dash and underscore, as machine IDs are. */
static BOOL plain(const char *text, size_t most) {
    size_t length = strlen(text);
    return length > 0 && length <= most &&
           strspn(text, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-") == length;
}

typedef NTSTATUS(WINAPI *Hash)(BCRYPT_ALG_HANDLE, PUCHAR, ULONG, PUCHAR, ULONG, PUCHAR, ULONG);

static BOOL sha256(const void *data, size_t size, BYTE out[32]) {
    Hash hash = (Hash)(void *)from_system(L"bcrypt.dll", "BCryptHash");
    return hash && hash(BCRYPT_SHA256_ALG_HANDLE, NULL, 0, (PUCHAR)data, (ULONG)size, out, 32) == 0;
}

/* Starts and ends are in Windows' own log, under Application. */
static void note(WORD kind, const wchar_t *text) {
    HANDLE log = RegisterEventSourceW(NULL, TITLE);
    if (!log) return;
    ReportEventW(log, kind, 0, 1, NULL, 1, 0, &text, NULL);
    DeregisterEventSource(log);
}
#endif
