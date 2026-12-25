python server/tests/fake_pc.py > pc.log 2>&1 &
sleep 4
for i in 1 2 3; do (cd android && gradle assembleDebug assembleDebugAndroidTest --no-daemon -q) && break; sleep 40; done
adb logcat -c
(cd android && gradle connectedDebugAndroidTest --no-daemon); r=$?
echo "=== E2E"; adb logcat -d | grep -E " E2E |PrintCanon|AndroidRuntime|TestRunner|chromium.*(CONSOLE|ERROR)" | tail -160
echo "=== CRASH"; adb logcat -b crash -d | tail -60; adb logcat -d | grep -E "ActivityManager.*(crash|died|kill)|lowmemory|F libc|chromium.*(ERROR|FATAL)" | tail -20
echo "=== PC"; grep -E "PRINT|Traceback|Error" pc.log
adb exec-out screencap -p | wc -c
adb pull /data/local/tmp/list1.png . ; adb pull /data/local/tmp/list2.png .
exit $r
