/* Sets up the helper for administrator windows, or removes it.
 *
 *   setup.exe /install ADDRESS COMPUTER KEY    KEY is the dashboard's public key, 128 hex digits
 *   setup.exe /remove
 *
 * Windows asks for administrator rights before this starts. Who gave the words
 * above is not known: any program of the user can start it. So it shows what it
 * was given, and a person compares that with the dashboard. The helper is
 * inside this program, and is written from memory: a file beside it could be
 * exchanged. It goes where only administrators may write, and so does the key.
 * The task that starts it may be started by the user and changed by nobody else.
 */
#include "common.h"
#include <taskschd.h>

#define HELPER L"helper.exe"

static int say(UINT kind, const wchar_t *text) {
    return MessageBoxW(NULL, text, L"Allmachine", kind | MB_SETFOREGROUND | MB_TOPMOST);
}

static int fail(const wchar_t *text) {
    say(MB_ICONERROR, text);
    return 1;
}

/* Whether the person at the screen is the administrator this runs as. With
 * another administrator's password it would be set up for the wrong account. */
static BOOL same_person(void) {
    BYTE mine[SECURITY_MAX_SID_SIZE], theirs[SECURITY_MAX_SID_SIZE];
    DWORD process = 0;
    HANDLE opened;
    BOOL good;
    if (!GetWindowThreadProcessId(GetShellWindow(), &process)) return FALSE;
    if (!(opened = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, process))) return FALSE;
    good = account(opened, theirs) && account(GetCurrentProcess(), mine) && EqualSid(mine, theirs);
    CloseHandle(opened);
    return good;
}

/* Runs one step with the task scheduler's root folder. */
static HRESULT with_tasks(HRESULT (*step)(ITaskFolder *, void *), void *more) {
    static const GUID scheduler = {0x0f87369f, 0xa4e5, 0x4cfc, {0xbd, 0x3e, 0x73, 0xe6, 0x15, 0x45, 0x72, 0xdd}};
    static const GUID service_id = {0x2faba4c7, 0x4da9, 0x4013, {0x96, 0x97, 0x20, 0xcc, 0x3f, 0xd4, 0x0f, 0x85}};
    ITaskService *service = NULL;
    ITaskFolder *root = NULL;
    VARIANT none;
    BSTR top = SysAllocString(L"\\");
    HRESULT result = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
    VariantInit(&none);
    if (SUCCEEDED(result)) result = CoCreateInstance(&scheduler, NULL, CLSCTX_INPROC_SERVER, &service_id, (void **)&service);
    if (SUCCEEDED(result)) result = ITaskService_Connect(service, none, none, none, none);
    if (SUCCEEDED(result)) result = ITaskService_GetFolder(service, top, &root);
    if (SUCCEEDED(result)) result = step(root, more);
    if (root) ITaskFolder_Release(root);
    if (service) ITaskService_Release(service);
    SysFreeString(top);
    CoUninitialize();
    return result;
}

static HRESULT add_task(ITaskFolder *root, void *helper) {
    static const wchar_t *form =
        L"<Task version=\"1.2\" xmlns=\"http://schemas.microsoft.com/windows/2004/02/mit/task\">"
        L"<RegistrationInfo><Description>Lets a viewer of the Allmachine dashboard use windows with administrator rights. Started by the Allmachine client.</Description></RegistrationInfo>"
        L"<Principals><Principal id=\"A\"><UserId>%ls</UserId><LogonType>InteractiveToken</LogonType><RunLevel>HighestAvailable</RunLevel></Principal></Principals>"
        L"<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"
        L"<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><AllowStartOnDemand>true</AllowStartOnDemand><ExecutionTimeLimit>PT12H</ExecutionTimeLimit><Priority>5</Priority></Settings>"
        L"<Actions Context=\"A\"><Exec><Command>\"%ls\"</Command></Exec></Actions></Task>";
    static wchar_t text[4096];
    wchar_t rule[400];
    BYTE sid[SECURITY_MAX_SID_SIZE];
    LPWSTR who = NULL;
    IRegisteredTask *made = NULL;
    VARIANT user, none, access;
    BSTR name, form_text;
    HRESULT result;
    if (!account(GetCurrentProcess(), sid) || !ConvertSidToStringSidW(sid, &who)) return E_FAIL;
    swprintf(text, sizeof text / sizeof *text, form, who, (wchar_t *)helper);
    /* The user may read and start it. Changing it would be a way to administrator rights. */
    swprintf(rule, sizeof rule / sizeof *rule, L"O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;GRGX;;;%ls)", who);
    VariantInit(&none);
    user.vt = access.vt = VT_BSTR;
    user.bstrVal = SysAllocString(who);
    access.bstrVal = SysAllocString(rule);
    name = SysAllocString(TITLE);
    form_text = SysAllocString(text);
    result = ITaskFolder_RegisterTask(root, name, form_text, TASK_CREATE_OR_UPDATE, user, none, TASK_LOGON_INTERACTIVE_TOKEN, access, &made);
    if (made) IRegisteredTask_Release(made);
    SysFreeString(name), SysFreeString(form_text), SysFreeString(user.bstrVal), SysFreeString(access.bstrVal);
    LocalFree(who);
    return result;
}

static HRESULT drop_task(ITaskFolder *root, void *unused) {
    BSTR name = SysAllocString(TITLE);
    HRESULT result = ITaskFolder_DeleteTask(root, name, 0);
    (void)unused;
    SysFreeString(name);
    return result == HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND) ? S_OK : result;
}

/* Writes a file whole or not at all. The folder is one only administrators may change. */
static BOOL put(const wchar_t *folder, const wchar_t *name, const void *data, DWORD size) {
    wchar_t final[MAX_PATH + 20], fresh[MAX_PATH + 24];
    DWORD wrote = 0;
    HANDLE file;
    BOOL good;
    swprintf(final, sizeof final / sizeof *final, L"%ls\\%ls", folder, name);
    swprintf(fresh, sizeof fresh / sizeof *fresh, L"%ls.new", final);
    file = CreateFileW(fresh, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) return FALSE;
    good = WriteFile(file, data, size, &wrote, NULL) && wrote == size && FlushFileBuffers(file);
    CloseHandle(file);
    if (good) good = MoveFileExW(fresh, final, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH);
    if (!good) DeleteFileW(fresh);
    return good;
}

/* What was made here, by name, and never the folder with whatever else is in it. */
static BOOL clean(const wchar_t *folder) {
    static const wchar_t *mine[] = {HELPER, HELPER L".new", CONFIG, CONFIG L".new"};
    wchar_t path[MAX_PATH + 24];
    for (size_t i = 0; i < sizeof mine / sizeof *mine; i++) {
        swprintf(path, sizeof path / sizeof *path, L"%ls\\%ls", folder, mine[i]);
        if (!DeleteFileW(path) && GetLastError() != ERROR_FILE_NOT_FOUND && GetLastError() != ERROR_PATH_NOT_FOUND) return FALSE;
    }
    return RemoveDirectoryW(folder) || GetLastError() == ERROR_FILE_NOT_FOUND || GetLastError() == ERROR_DIR_NOT_EMPTY;
}

/* A new folder, or the one from before, readable by all and changed by administrators only. */
static BOOL make_folder(const wchar_t *folder) {
    SECURITY_ATTRIBUTES access = {sizeof access, NULL, FALSE};
    DWORD kind;
    BOOL good = FALSE;
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(
            L"O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;GRGX;;;BU)", SDDL_REVISION_1, &access.lpSecurityDescriptor, NULL)) return FALSE;
    if (CreateDirectoryW(folder, &access)) good = TRUE;
    else if (GetLastError() == ERROR_ALREADY_EXISTS) {
        kind = GetFileAttributesW(folder);
        good = kind != INVALID_FILE_ATTRIBUTES && kind & FILE_ATTRIBUTE_DIRECTORY && !(kind & FILE_ATTRIBUTE_REPARSE_POINT) &&
               SetFileSecurityW(folder, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION, access.lpSecurityDescriptor);
    }
    LocalFree(access.lpSecurityDescriptor);
    return good;
}

static int install(const char *address, const char *machine, const char *key) {
    BYTE point[KEY_BYTES], digest[32];
    wchar_t folder[MAX_PATH], helper[MAX_PATH + 20], print[48] = L"";
    static wchar_t text[2000];
    char config[300];
    HRSRC found = FindResourceW(NULL, MAKEINTRESOURCEW(1), (LPCWSTR)RT_RCDATA);
    HGLOBAL loaded = found ? LoadResource(NULL, found) : NULL;
    const void *inside = loaded ? LockResource(loaded) : NULL;
    if (!inside) return fail(L"This setup program is incomplete. Download it again.");
    if (strncmp(address, "https://", 8) || !plain(address + 8, 200) || !plain(machine, 64) || strlen(key) != 2 * KEY_BYTES ||
        !unhex(key, point, KEY_BYTES))
        return fail(L"The setup was started with words it does not know. Start it from the Allmachine client.");
    if (!same_person())
        return fail(L"The account that is signed in on this computer has to be an administrator itself. Nothing was changed.");
    if (!sha256(point, sizeof point, digest) || !home(folder)) return fail(L"Windows did not answer as expected. Nothing was changed.");
    for (int i = 0; i < 16; i++) swprintf(print + wcslen(print), 8, i && i % 2 == 0 ? L" %02x" : L"%02x", digest[i]);
    swprintf(text, sizeof text / sizeof *text,
             L"Allow windows with administrator rights?\n\n"
             L"Administrators of this Allmachine dashboard could then use such windows on this computer through the remote desktop. "
             L"That makes them administrators of this computer: they can start and change anything on it.\n\n"
             L"Dashboard:\t%hs\nComputer:\t%hs\nKey:\t\t%ls\n\n"
             L"Compare the key with the one the dashboard shows for this computer. If it differs, choose No: another program may have started this.",
             address, machine, print);
    if (say(MB_YESNO | MB_DEFBUTTON2 | MB_ICONWARNING, text) != IDYES) return 5;
    swprintf(helper, sizeof helper / sizeof *helper, L"%ls\\%ls", folder, HELPER);
    snprintf(config, sizeof config, "1\n%s\n%s\n", machine, key);
    if (!make_folder(folder) || !put(folder, HELPER, inside, SizeofResource(NULL, found)) || !put(folder, CONFIG, config, (DWORD)strlen(config)))
        return fail(L"The helper could not be written. Close the remote desktop of this computer and try again.");
    if (FAILED(with_tasks(add_task, helper))) {
        clean(folder);
        return fail(L"Windows did not take the task that starts the helper. It was removed again.");
    }
    note(EVENTLOG_INFORMATION_TYPE, L"Set up: viewers of the dashboard may be allowed to control windows with administrator rights.");
    say(MB_ICONINFORMATION, L"Windows with administrator rights are allowed now. The Allmachine client can take this back at any time.");
    return 0;
}

static int removal(void) {
    wchar_t folder[MAX_PATH];
    if (!home(folder) || FAILED(with_tasks(drop_task, NULL))) return fail(L"The task that starts the helper could not be removed. Try again.");
    if (!clean(folder)) return fail(L"The helper is in use. Close the remote desktop of this computer and try again.");
    note(EVENTLOG_INFORMATION_TYPE, L"Removed: windows with administrator rights are out of reach for viewers of the dashboard.");
    return 0;
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE before, PWSTR line, int show) {
    static char words[5][256];
    int count = 0;
    LPWSTR *given;
    (void)instance, (void)before, (void)line, (void)show;
    given = CommandLineToArgvW(GetCommandLineW(), &count);
    if (rights(GetCurrentProcess()) < ELEVATED) return fail(L"This needs administrator rights.");
    if (!given || count > 5) return fail(L"Start this from the Allmachine client.");
    for (int i = 1; i < count; i++)
        if (!WideCharToMultiByte(CP_UTF8, 0, given[i], -1, words[i], sizeof words[i], NULL, NULL)) return fail(L"Start this from the Allmachine client.");
    if (count == 5 && !strcmp(words[1], "/install")) return install(words[2], words[3], words[4]);
    if (count == 2 && !strcmp(words[1], "/remove")) return removal();
    return fail(L"Start this from the Allmachine client: Remote desktop, Allow windows with administrator rights.");
}
