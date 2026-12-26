import android.os.Binder;
import android.os.IBinder;
import android.os.Parcel;
import android.os.RemoteException;

import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.EOFException;
import java.io.FileDescriptor;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;

/** The vendor's Bluetooth HAL as an H4 stream on stdin and stdout, for eidolon-bt.py on the Arch side
 * (docs/BLUETOOTH.md). "initialized STATUS" on stderr says how the chip's start went, 0 is good.
 * End of input closes the HAL, which turns the chip off. Run by app_process inside the small Android. */
public final class BtBridge {
    private static final String HCI = "android.hardware.bluetooth.IBluetoothHci";
    // The numbers of the calls in IBluetoothHci.aidl and IBluetoothHciCallbacks.aidl.
    private static final int CLOSE = 1, INITIALIZE = 2, SEND_ACL = 3, SEND_COMMAND = 4, SEND_ISO = 5, SEND_SCO = 6;
    private static final int ON_ACL = 1, ON_EVENT = 2, ON_INITIALIZED = 3, ON_ISO = 4, ON_SCO = 5;
    // H4 packet types.
    private static final int COMMAND = 1, ACL = 2, SCO = 3, EVENT = 4, ISO = 5;

    private static final DataOutputStream out = new DataOutputStream(new FileOutputStream(FileDescriptor.out));
    private static IBinder hal;

    private static void call(int code, byte[] packet, IBinder callbacks) throws RemoteException {
        Parcel data = Parcel.obtain(), reply = Parcel.obtain();
        data.writeInterfaceToken(HCI);
        if (packet != null) data.writeByteArray(packet);
        if (callbacks != null) data.writeStrongBinder(callbacks);
        hal.transact(code, data, reply, 0);
        reply.readException();
        reply.recycle();
        data.recycle();
    }

    private static void end(int status, String why) {
        System.err.println(why);
        Runtime.getRuntime().halt(status); // at once: nothing of this process is worth a tidy end
    }

    public static void main(String[] args) throws Exception {
        hal = (IBinder) Class.forName("android.os.ServiceManager")
            .getMethod("waitForService", String.class).invoke(null, HCI + "/default");
        if (hal == null) end(1, "no " + HCI);
        hal.linkToDeath(() -> end(1, "the HAL ended"), 0);
        Binder callbacks = new Binder() {
            @Override protected boolean onTransact(int code, Parcel data, Parcel reply, int flags) throws RemoteException {
                if (code < ON_ACL || code > ON_SCO) return super.onTransact(code, data, reply, flags);
                data.enforceInterface(HCI + "Callbacks");
                if (code == ON_INITIALIZED) {
                    int status = data.readInt();
                    System.err.println("initialized " + status);
                    if (status != 0) end(1, "the chip did not start");
                    reply.writeNoException();   // without it the HAL takes this client for dead
                    return true;
                }
                byte[] packet = data.createByteArray();
                try {
                    synchronized (out) {
                        out.write(code == ON_ACL ? ACL : code == ON_EVENT ? EVENT : code == ON_ISO ? ISO : SCO);
                        out.write(packet);
                        out.flush();
                    }
                } catch (IOException e) {
                    end(1, "nobody reads");
                }
                reply.writeNoException();
                return true;
            }
        };
        callbacks.attachInterface(null, HCI + "Callbacks");
        Binder.class.getMethod("markVintfStability").invoke(callbacks);
        call(INITIALIZE, null, callbacks);
        DataInputStream in = new DataInputStream(new FileInputStream(FileDescriptor.in));
        try {
            while (true) {
                int type = in.readUnsignedByte();
                if (type != COMMAND && type != ACL && type != SCO && type != ISO) end(1, "not a packet: type " + type);
                // command: opcode, length; ACL: handle, length (16 bits); SCO: handle, length; ISO: handle, length (14 bits)
                boolean small = type == COMMAND || type == SCO;
                byte[] head = new byte[small ? 3 : 4];
                in.readFully(head);
                int length = small ? head[2] & 0xff : (head[2] & 0xff) | (head[3] & (type == ISO ? 0x3f : 0xff)) << 8;
                byte[] packet = new byte[head.length + length];
                System.arraycopy(head, 0, packet, 0, head.length);
                in.readFully(packet, head.length, length);
                call(type == COMMAND ? SEND_COMMAND : type == ACL ? SEND_ACL : type == ISO ? SEND_ISO : SEND_SCO, packet, null);
            }
        } catch (EOFException e) {
            call(CLOSE, null, null);
            end(0, "closed");
        }
    }
}
