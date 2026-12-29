/* Hands signed keyboard and mouse input to windows with administrator rights.
 *
 * Windows takes no input for such a window from an ordinary program. This one
 * has the rights, and it takes input only from the dashboard: each event is
 * signed there. The ordinary client brings the events over a pipe and is not
 * trusted, since every program of the same user can speak in its place.
 *
 * An event is 124 bytes, numbers with the highest byte first:
 *   0 "AMI1"   4 kind   5 buttons, or 1 for a key that goes down
 *   6 x        8 y      10 keysym   14 counter (8)   22 tick (4)   26 zero (2)
 *  28 session (16)      44 computer (16)              60 signature (64)
 *
 * The session is a number this program makes up when it starts, the counter
 * only rises, and the tick is one this program gave out at most two seconds
 * ago. So an event can be used once, on this computer, in this run, and now.
 * Anything unexpected ends the program, and it lets go of what it held.
 */
#include "common.h"

#define EVENT 124
#define SIGNED 60
#define TICK 250          /* milliseconds */
#define FRESH 8           /* ticks an event may be old */
#define IDLE (10 * 60000) /* milliseconds without an event */
#define GREETING 10000    /* milliseconds until the first one */
enum { BEGIN = 1, POINTER = 2, KEY = 3, END = 4 };
/* Why it ended, told to the client in one byte. */
enum { ASKED = 1, STOPPED = 2, QUIET = 3, LATE = 4, REFUSED = 5, GONE = 6, TROUBLE = 7 };

typedef NTSTATUS(WINAPI *Import)(BCRYPT_ALG_HANDLE, BCRYPT_KEY_HANDLE, LPCWSTR, BCRYPT_KEY_HANDLE *, PUCHAR, ULONG, ULONG);
typedef NTSTATUS(WINAPI *Verify)(BCRYPT_KEY_HANDLE, void *, PUCHAR, ULONG, PUCHAR, ULONG, ULONG);
typedef NTSTATUS(WINAPI *Random)(BCRYPT_ALG_HANDLE, PUCHAR, ULONG, ULONG);

static BCRYPT_KEY_HANDLE dashboard;
static Verify verify;
static BYTE session[16], computer[16];
static uint64_t counter;
static DWORD tick;
static BOOL begun, stopped;
static BYTE buttons;
static BOOL held[256];
static HWND banner;
/* Here and not in a function: Windows writes to them until a read is over. */
static OVERLAPPED reading;
static BYTE event[EVENT + 1];
static BOOL waiting;

/* The viewer's names for keys that type no character, and Windows' numbers. The
 * same as RFB_KEYS in client.py, which tests/test_admin_input.py compares. */
static const struct { DWORD keysym; BYTE vk; } KEYS[] = {
    {0xFF08, 0x08}, {0xFF09, 0x09}, {0xFF0D, 0x0D}, {0xFF8D, 0x0D}, {0xFF1B, 0x1B}, {0xFF63, 0x2D},
    {0xFFFF, 0x2E}, {0xFF50, 0x24}, {0xFF57, 0x23}, {0xFF55, 0x21}, {0xFF56, 0x22}, {0xFF51, 0x25},
    {0xFF52, 0x26}, {0xFF53, 0x27}, {0xFF54, 0x28}, {0xFFE1, 0xA0}, {0xFFE2, 0xA1}, {0xFFE3, 0xA2},
    {0xFFE4, 0xA3}, {0xFFE9, 0xA4}, {0xFFEA, 0xA5}, {0xFE03, 0xA5}, {0xFFE7, 0x5B}, {0xFFE8, 0x5C},
    {0xFFEB, 0x5B}, {0xFFEC, 0x5C}, {0xFFE5, 0x14}, {0xFF67, 0x5D}, {0xFF61, 0x2C}, {0xFF13, 0x13},
    {0xFF14, 0x91}, {0xFF7F, 0x90},
};

static uint64_t number(const BYTE *at, int size) {
    uint64_t value = 0;
    while (size--) value = value << 8 | *at++;
    return value;
}

static BYTE key_of(DWORD keysym) {
    if (keysym >= 0xFFBE && keysym < 0xFFBE + 12) return (BYTE)(0x70 + keysym - 0xFFBE);
    if (keysym >= 0xFFB0 && keysym < 0xFFB0 + 10) return (BYTE)(0x60 + keysym - 0xFFB0);
    for (size_t i = 0; i < sizeof KEYS / sizeof *KEYS; i++)
        if (KEYS[i].keysym == keysym) return KEYS[i].vk;
    return 0;
}

static void press(WORD vk, WORD scan, DWORD flags) {
    INPUT input = {0};
    /* Keys Windows tells apart from their number pad twins by an extra flag. */
    static const BYTE extended[] = {0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0xA3, 0xA5, 0x5B, 0x5C, 0x5D};
    if (vk && memchr(extended, vk, sizeof extended)) flags |= KEYEVENTF_EXTENDEDKEY;
    input.type = INPUT_KEYBOARD;
    input.ki.wVk = vk;
    input.ki.wScan = scan;
    input.ki.dwFlags = flags;
    SendInput(1, &input, sizeof input);
}

static void mouse(DWORD flags, DWORD data) {
    INPUT input = {0};
    input.type = INPUT_MOUSE;
    input.mi.dwFlags = flags;
    input.mi.mouseData = data;
    SendInput(1, &input, sizeof input);
}

static void type(BOOL down, DWORD keysym) {
    DWORD up = down ? 0 : KEYEVENTF_KEYUP;
    BYTE vk = key_of(keysym);
    if (!vk) {
        DWORD code = keysym >= 0x01000000 ? keysym - 0x01000000 : keysym;
        BOOL shortcut = held[0xA2] || held[0xA3] || held[0xA4] || held[0xA5] || held[0x5B] || held[0x5C];
        if (code < 0x20 || code > 0x10FFFF || (code >= 0x7F && code < 0xA0)) return;
        if (!shortcut || code >= 0x80) {
            if (code >= 0x10000) {
                press(0, (WORD)(0xD800 + ((code - 0x10000) >> 10)), KEYEVENTF_UNICODE | up);
                press(0, (WORD)(0xDC00 + ((code - 0x10000) & 0x3FF)), KEYEVENTF_UNICODE | up);
            } else
                press(0, (WORD)code, KEYEVENTF_UNICODE | up);
            return;
        }
        /* With Ctrl, Alt or the Windows key the key is meant, not its character. */
        vk = (BYTE)(VkKeyScanW((WCHAR)code) & 0xFF);
        if (vk == 0xFF) return;
    }
    held[vk] = down;
    press(vk, 0, up);
}

static void point(BYTE mask, int x, int y) {
    static const DWORD down[] = {MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_RIGHTDOWN};
    static const DWORD up[] = {MOUSEEVENTF_LEFTUP, MOUSEEVENTF_MIDDLEUP, MOUSEEVENTF_RIGHTUP};
    SetCursorPos(x, y);
    for (int i = 0; i < 3; i++)
        if ((mask ^ buttons) & 1 << i) mouse(mask & 1 << i ? down[i] : up[i], 0);
    if (mask & 8 && !(buttons & 8)) mouse(MOUSEEVENTF_WHEEL, WHEEL_DELTA);
    if (mask & 16 && !(buttons & 16)) mouse(MOUSEEVENTF_WHEEL, (DWORD)-WHEEL_DELTA);
    buttons = mask;
}

static void let_go(void) {
    POINT at;
    for (int vk = 0; vk < 256; vk++)
        if (held[vk]) press((WORD)vk, 0, KEYEVENTF_KEYUP);
    memset(held, 0, sizeof held);
    if (buttons && GetCursorPos(&at)) point(0, at.x, at.y);
}

/* Only for a window that the client itself cannot reach. */
static BOOL wanted(void) {
    HWND window = GetForegroundWindow();
    DWORD process = 0, has = 0;
    HANDLE opened;
    if (!window || window == banner || !GetWindowThreadProcessId(window, &process)) return FALSE;
    opened = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, process);
    if (!opened) return FALSE;
    has = rights(opened);
    CloseHandle(opened);
    return has > ORDINARY;
}

/* Checks an event and does it. Returns 0, or why everything ends. */
static int take(void) {
    BYTE digest[32], kind = event[4], mask = event[5];
    uint64_t count = number(event + 14, 8);
    DWORD given = (DWORD)number(event + 22, 4), keysym = (DWORD)number(event + 10, 4);
    if (!sha256(event, SIGNED, digest) || verify(dashboard, NULL, digest, 32, event + SIGNED, 64, 0) != 0) return REFUSED;
    if (memcmp(event, "AMI1", 4) || event[26] || event[27]) return REFUSED;
    if (memcmp(event + 28, session, 16) || memcmp(event + 44, computer, 16)) return REFUSED;
    if (count <= counter || given > tick) return REFUSED;
    if (tick - given > FRESH) return LATE;
    counter = count;
    if ((kind == BEGIN) == begun) return REFUSED;
    if (kind == BEGIN) {
        begun = TRUE;
        note(EVENTLOG_INFORMATION_TYPE, L"A viewer of the dashboard may now control windows with administrator rights.");
        ShowWindow(banner, SW_SHOWNOACTIVATE);
    } else if (kind == POINTER) {
        /* What was pressed here is let go of here, whatever is in front by then. */
        if (wanted() || buttons) point(mask, (int)number(event + 6, 2), (int)number(event + 8, 2));
    } else if (kind == KEY) {
        BYTE vk = key_of(keysym);
        if (wanted() || (!mask && vk && held[vk])) type(mask == 1, keysym);
    } else if (kind == END)
        return ASKED;
    else
        return REFUSED;
    return 0;
}

static LRESULT CALLBACK on_banner(HWND window, UINT message, WPARAM first, LPARAM second) {
    if (message == WM_COMMAND || message == WM_CLOSE) {
        stopped = TRUE;
        return 0;
    }
    return DefWindowProcW(window, message, first, second);
}

static void make_banner(HINSTANCE instance) {
    WNDCLASSW kind = {0};
    HFONT font = (HFONT)GetStockObject(DEFAULT_GUI_FONT);
    HWND label, stop;
    int width = 470, height = 44;
    kind.lpfnWndProc = on_banner;
    kind.hInstance = instance;
    kind.hbrBackground = (HBRUSH)(COLOR_INFOBK + 1);
    kind.hCursor = LoadCursorW(NULL, (LPCWSTR)IDC_ARROW);
    kind.lpszClassName = L"AllmachineAdminInput";
    RegisterClassW(&kind);
    /* On top and never in front: it must not take the keyboard. */
    banner = CreateWindowExW(WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, kind.lpszClassName, L"Allmachine", WS_POPUP | WS_BORDER,
                             (GetSystemMetrics(SM_CXSCREEN) - width) / 2, 0, width, height, NULL, NULL, instance, NULL);
    label = CreateWindowExW(0, L"STATIC", L"Allmachine: a remote viewer controls windows with administrator rights.", WS_CHILD | WS_VISIBLE | SS_CENTERIMAGE,
                            10, 6, 370, 30, banner, NULL, instance, NULL);
    stop = CreateWindowExW(0, L"BUTTON", L"Stop", WS_CHILD | WS_VISIBLE, 390, 8, 66, 26, banner, (HMENU)1, instance, NULL);
    SendMessageW(label, WM_SETFONT, (WPARAM)font, TRUE);
    SendMessageW(stop, WM_SETFONT, (WPARAM)font, TRUE);
}

/* The dashboard's key and this computer's name, as the setup program wrote them. */
static BOOL load(void) {
    struct { BCRYPT_ECCKEY_BLOB head; BYTE key[KEY_BYTES]; } blob;
    Import import = (Import)(void *)from_system(L"bcrypt.dll", "BCryptImportKeyPair");
    Random random = (Random)(void *)from_system(L"bcrypt.dll", "BCryptGenRandom");
    char text[512] = {0}, *machine, *key, *end;
    wchar_t path[MAX_PATH], file[MAX_PATH + 20];
    BYTE digest[32];
    DWORD got = 0;
    HANDLE opened;
    verify = (Verify)(void *)from_system(L"bcrypt.dll", "BCryptVerifySignature");
    if (!import || !random || !verify || !home(path)) return FALSE;
    swprintf(file, sizeof file / sizeof *file, L"%ls\\%ls", path, CONFIG);
    opened = CreateFileW(file, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (opened == INVALID_HANDLE_VALUE) return FALSE;
    if (!ReadFile(opened, text, sizeof text - 1, &got, NULL)) got = 0;
    CloseHandle(opened);
    if (got < 2 || memcmp(text, "1\n", 2)) return FALSE;
    machine = text + 2;
    if (!(end = strchr(machine, '\n'))) return FALSE;
    *end = 0;
    key = end + 1;
    if (!(end = strchr(key, '\n')) || end - key != 2 * KEY_BYTES) return FALSE;
    blob.head.dwMagic = BCRYPT_ECDSA_PUBLIC_P256_MAGIC;
    blob.head.cbKey = 32;
    if (!plain(machine, 64) || !unhex(key, blob.key, KEY_BYTES)) return FALSE;
    if (!sha256(machine, strlen(machine), digest)) return FALSE;
    memcpy(computer, digest, 16);
    return import(BCRYPT_ECDSA_P256_ALG_HANDLE, NULL, BCRYPT_ECCPUBLIC_BLOB, &dashboard, (PUCHAR)&blob, sizeof blob, 0) == 0 &&
           random(NULL, session, sizeof session, BCRYPT_USE_SYSTEM_PREFERRED_RNG) == 0;
}

/* A pipe that only this user can open, on this computer, and that nobody else had first. */
static HANDLE listen(void) {
    BYTE sid[SECURITY_MAX_SID_SIZE];
    LPWSTR who = NULL;
    wchar_t rule[300], name[80];
    SECURITY_ATTRIBUTES access = {sizeof access, NULL, FALSE};
    HANDLE pipe = INVALID_HANDLE_VALUE;
    DWORD number = 0;
    if (!account(GetCurrentProcess(), sid) || !ConvertSidToStringSidW(sid, &who)) return pipe;
    ProcessIdToSessionId(GetCurrentProcessId(), &number);
    swprintf(name, sizeof name / sizeof *name, L"\\\\.\\pipe\\allmachine-admin-input-%lu", number);
    swprintf(rule, sizeof rule / sizeof *rule, L"D:P(A;;GRGW;;;%ls)(A;;GA;;;BA)", who);
    LocalFree(who);
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(rule, SDDL_REVISION_1, &access.lpSecurityDescriptor, NULL)) return pipe;
    pipe = CreateNamedPipeW(name, PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE | FILE_FLAG_OVERLAPPED,
                            PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_REJECT_REMOTE_CLIENTS, 1, 4096, 65536, 0, &access);
    LocalFree(access.lpSecurityDescriptor);
    return pipe;
}

/* By itself Windows lets every program of the user end this one, and what it
 * holds down would stay down. They may ask about it, and no more. */
static BOOL shut(void) {
    BYTE sid[SECURITY_MAX_SID_SIZE];
    LPWSTR who = NULL;
    wchar_t rule[300];
    PSECURITY_DESCRIPTOR access = NULL;
    BOOL good;
    if (!account(GetCurrentProcess(), sid) || !ConvertSidToStringSidW(sid, &who)) return FALSE;
    swprintf(rule, sizeof rule / sizeof *rule, L"D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;0x1000;;;%ls)", who);
    LocalFree(who);
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(rule, SDDL_REVISION_1, &access, NULL)) return FALSE;
    good = SetKernelObjectSecurity(GetCurrentProcess(), DACL_SECURITY_INFORMATION, access);
    LocalFree(access);
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(L"D:P(A;;GA;;;SY)(A;;GA;;;BA)", SDDL_REVISION_1, &access, NULL)) return FALSE;
    good = good && SetKernelObjectSecurity(GetCurrentThread(), DACL_SECURITY_INFORMATION, access);
    LocalFree(access);
    return good;
}

/* Never waits long: a client that does not read must not hold this up. */
static BOOL tell(HANDLE pipe, const void *data, DWORD size) {
    OVERLAPPED wait = {0};
    DWORD sent = 0;
    BOOL good;
    wait.hEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!wait.hEvent) return FALSE;
    good = WriteFile(pipe, data, size, NULL, &wait) || GetLastError() == ERROR_IO_PENDING;
    if (good && WaitForSingleObject(wait.hEvent, 500) != WAIT_OBJECT_0) CancelIoEx(pipe, &wait);
    good = good && GetOverlappedResult(pipe, &wait, &sent, TRUE) && sent == size;
    CloseHandle(wait.hEvent);
    return good;
}

static void windows_messages(void) {
    MSG message;
    while (PeekMessageW(&message, NULL, 0, 0, PM_REMOVE)) {
        TranslateMessage(&message);
        DispatchMessageW(&message);
    }
}

static int serve(HANDLE pipe) {
    BYTE hello[18] = {'H', 1}, beat[5] = {'T'};
    ULONGLONG started = GetTickCount64(), last = started;
    BOOL connected = FALSE;
    reading.hEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!reading.hEvent) return TROUBLE;
    if (!ConnectNamedPipe(pipe, &reading)) {
        DWORD said = GetLastError();
        if (said == ERROR_PIPE_CONNECTED) SetEvent(reading.hEvent);
        else if (said != ERROR_IO_PENDING) return TROUBLE;
    }
    memcpy(hello + 2, session, 16);
    for (;;) {
        ULONGLONG now = GetTickCount64();
        DWORD due = (DWORD)((now - started) / TICK), got = 0;
        windows_messages();
        if (stopped) return STOPPED;
        if (!begun && now - started > GREETING) return QUIET;
        if (now - last > IDLE) return QUIET;
        if (connected && due > tick) {
            tick = due;
            for (int i = 0; i < 4; i++) beat[1 + i] = (BYTE)(tick >> (24 - 8 * i));
            if (!tell(pipe, beat, sizeof beat)) return GONE;
            if (begun) SetWindowPos(banner, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
        }
        if (connected && !waiting) {
            ResetEvent(reading.hEvent);
            if (!ReadFile(pipe, event, sizeof event, NULL, &reading) && GetLastError() != ERROR_IO_PENDING)
                return GetLastError() == ERROR_MORE_DATA ? REFUSED : GONE;
            waiting = TRUE;
        }
        if (MsgWaitForMultipleObjects(1, &reading.hEvent, FALSE, TICK / 5, QS_ALLINPUT) != WAIT_OBJECT_0) continue;
        if (!connected) {
            connected = TRUE;
            if (!tell(pipe, hello, sizeof hello)) return GONE;
            continue;
        }
        waiting = FALSE;
        if (!GetOverlappedResult(pipe, &reading, &got, FALSE)) return GetLastError() == ERROR_MORE_DATA ? REFUSED : GONE;
        if (got != EVENT) return REFUSED;
        int over = take();
        if (over) return over;
        last = GetTickCount64();
    }
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE before, PWSTR line, int show) {
    static const wchar_t *WHY[] = {L"", L"The viewer ended it.", L"Stopped at this computer.", L"It was not used.",
                                   L"An input came too late.", L"An input was refused.", L"The connection ended.", L"It could not go on."};
    BYTE bye[2] = {'E'};
    wchar_t text[200];
    HANDLE pipe;
    (void)before, (void)line, (void)show;
    if (rights(GetCurrentProcess()) < ELEVATED || !shut() || !load()) return 2;
    pipe = listen();
    if (pipe == INVALID_HANDLE_VALUE) {
        note(EVENTLOG_WARNING_TYPE, L"Another program holds the name this one listens on. Nothing was started.");
        return 3;
    }
    SetProcessDPIAware(); /* real pixels, as the client counts them */
    make_banner(instance);
    bye[1] = (BYTE)serve(pipe);
    let_go();
    if (waiting) {
        DWORD got;
        CancelIoEx(pipe, &reading);
        GetOverlappedResult(pipe, &reading, &got, TRUE);
    }
    ShowWindow(banner, SW_HIDE);
    if (begun) {
        swprintf(text, sizeof text / sizeof *text, L"Control of windows with administrator rights has ended. %ls", WHY[bye[1]]);
        note(bye[1] == REFUSED ? EVENTLOG_WARNING_TYPE : EVENTLOG_INFORMATION_TYPE, text);
    }
    tell(pipe, bye, sizeof bye);
    CloseHandle(pipe);
    return 0;
}
