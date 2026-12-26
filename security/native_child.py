"""Offline process entry point. Fail closed before any supplied code is loaded."""
import ctypes
import errno
import os
import platform
import resource
import sys


def confine(folder,readonly):
    if (os.geteuid()==0 or platform.system()!="Linux" or platform.machine() not in ("x86_64","aarch64")
        or not os.path.isabs(folder) or os.path.realpath(folder)!=folder or os.stat(folder).st_uid!=os.geteuid()):
        raise PermissionError()
    lib=ctypes.CDLL(None,use_errno=True)
    sandbox=ctypes.CDLL("libseccomp.so.2",use_errno=True)
    if lib.prctl(38,1,0,0,0)!=0:
        raise PermissionError()
    for resource_id,limit in [(resource.RLIMIT_CORE,0),(resource.RLIMIT_CPU,12),(resource.RLIMIT_FSIZE,8<<20),
                              (resource.RLIMIT_AS,192<<20),(resource.RLIMIT_NOFILE,64)]:
        _,hard=resource.getrlimit(resource_id)
        if hard!=resource.RLIM_INFINITY:
            limit=min(hard,limit)
        resource.setrlimit(resource_id,(limit,limit))
    # Linux Landlock ABI >= 3 is required for truncation to be mediated.
    abi=lib.syscall(444,0,0,1)
    if abi<3:
        raise PermissionError()
    handled=ctypes.c_uint64((1<<15)-1)
    ruleset=lib.syscall(444,ctypes.byref(handled),ctypes.sizeof(handled),0)
    if ruleset<0:
        raise PermissionError()
    class Rule(ctypes.Structure):
        _layout_="ms"
        _pack_=1
        _fields_=[("allowed_access",ctypes.c_uint64),("parent_fd",ctypes.c_int32)]

    def allow(path,rights):
        handle=os.open(path,os.O_PATH|os.O_CLOEXEC)
        try:
            rule=Rule(rights,handle)
            if lib.syscall(445,ruleset,1,ctypes.byref(rule),0):
                raise PermissionError()
        finally:
            os.close(handle)
    try:
        allow("/usr",1|4|8)
        for file in ("/etc/ld.so.cache","/dev/urandom","/dev/zero"):
            if os.path.isfile(file) or file.startswith("/dev/"):
                allow(file,4)
        allow("/dev/null",2|4)
        allow(folder,4|8 if readonly else 2|4|8|16|32|128|256|4096|8192|16384)
        if lib.syscall(446,ruleset,0):
            raise PermissionError()
    finally:
        os.close(ruleset)

    sandbox.seccomp_init.restype=ctypes.c_void_p
    ctx=ctypes.c_void_p(sandbox.seccomp_init(0x7fff0000))
    if not ctx.value:
        raise PermissionError()
    deny=0x00050000|errno.EPERM
    blocked=("socket socketpair connect bind listen accept accept4 sendto sendmsg recvmmsg sendmmsg "
             "keyctl request_key add_key ptrace process_vm_readv process_vm_writev pidfd_getfd "
             "mount umount2 pivot_root open_by_handle_at name_to_handle_at chroot bpf perf_event_open "
             "init_module finit_module delete_module setns unshare io_uring_setup "
             "userfaultfd setsid setpgid kill tkill tgkill pidfd_send_signal kexec_load syscall").split()
    for name in blocked:
        num=sandbox.seccomp_syscall_resolve_name(name.encode())
        if num>=0 and sandbox.seccomp_rule_add(ctx,deny,num,0)!=0:
            raise PermissionError()
    if sandbox.seccomp_load(ctx)!=0:
        raise PermissionError()
    sandbox.seccomp_release(ctx)


if __name__=="__main__":
    try:
        confine(sys.argv[1],sys.argv[2]=="ro")
        os.umask(0o077)
        os.execve(sys.argv[3],sys.argv[3:],dict(os.environ))
    except BaseException:
        os.write(2,b"ISOLATION_UNAVAILABLE\n")
        os._exit(125)
