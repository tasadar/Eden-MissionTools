import ctypes,os,time,sys
pid=int(sys.argv[1])
k=ctypes.WinDLL('kernel32',use_last_error=True)
k.FreeConsole()
if not k.AttachConsole(pid): raise ctypes.WinError(ctypes.get_last_error())
try:
 a=(ctypes.c_ulong*32)()
 n=k.GetConsoleProcessList(a,32)
 print('Console PIDs',a[:n],flush=True)
 if n!=2 or set(a[:n])!={pid,os.getpid()}: raise RuntimeError('shared console')
 if not k.SetConsoleCtrlHandler(None,True): raise ctypes.WinError(ctypes.get_last_error())
 if not k.GenerateConsoleCtrlEvent(0,0): raise ctypes.WinError(ctypes.get_last_error())
 time.sleep(1)
finally:
 k.FreeConsole()
