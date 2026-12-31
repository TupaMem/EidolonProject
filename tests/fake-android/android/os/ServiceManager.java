package android.os;
/** A Bluetooth HAL for tests/test_android_services.py (and a sound server's name for tests/test_calls.py): says on stderr what it was asked and sends
 * every packet back; a command comes back as an event. STATUS is how its chip starts, opcode ff ff kills it. */
public class ServiceManager {
    static final String HCI = "android.hardware.bluetooth.IBluetoothHci";
    static IBinder callbacks;
    static IBinder.DeathRecipient death;

    static void back(int code, Object value) throws RemoteException {
        Parcel p = Parcel.obtain();
        p.writeInterfaceToken(HCI + "Callbacks");
        if (value instanceof byte[]) p.writeByteArray((byte[]) value); else p.writeInt((Integer) value);
        callbacks.transact(code, p, Parcel.obtain(), 1);
    }

    public static IBinder waitForService(String name) {
        if (name.equals("media.audio_policy")) return new Binder();
        if (!name.equals(HCI + "/default")) return null;
        return new Binder() {
            @Override public void linkToDeath(DeathRecipient r, int flags) { death = r; }
            @Override protected boolean onTransact(int code, Parcel data, Parcel reply, int flags) throws RemoteException {
                data.enforceInterface(HCI);
                if (code == 1) { System.err.println("hal: close"); return true; }
                if (code == 2) {
                    callbacks = data.readStrongBinder();
                    if (!((Binder) callbacks).vintf) throw new RemoteException();
                    back(3, Integer.valueOf(System.getenv().getOrDefault("STATUS", "0")));
                    return true;
                }
                byte[] packet = data.createByteArray();
                System.err.println("hal: " + code + " " + packet.length);
                if (code == 4 && packet[0] == -1 && packet[1] == -1) death.binderDied();
                back(new int[] { 1, 2, 4, 5 }[code - 3], packet);
                return true;
            }
        };
    }
}
