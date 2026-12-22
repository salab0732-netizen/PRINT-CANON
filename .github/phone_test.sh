python server/tests/fake_pc.py > pc.log 2>&1 &
sleep 4
adb logcat -c
(cd android && gradle connectedDebugAndroidTest --no-daemon); r=$?
echo "=== E2E"; adb logcat -d | grep -E " E2E |PrintCanon|AndroidRuntime" | tail -120
echo "=== PC"; grep -E "PRINT|Traceback|Error" pc.log
exit $r
