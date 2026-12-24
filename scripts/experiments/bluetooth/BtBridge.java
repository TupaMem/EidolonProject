// The vendor Bluetooth HAL as an H4 stream on stdin/stdout, for eidolon-bt on the Linux side.
import android.os.*;
import java.io.*;

public class BtBridge {
    static final String HCI = "android.hardware.bluetooth.IBluetoothHci";
    static final DataOutputStream out = new DataOutputStream(new FileOutputStream(FileDescriptor.out));
    static IBinder hal;

    static void call(int code, byte[] packet, IBinder cb) throws RemoteException {
        Parcel data = Parcel.obtain(), reply = Parcel.obtain();
        data.writeInterfaceToken(HCI);
        if (packet != null) data.writeByteArray(packet);
        if (cb != null) data.writeStrongBinder(cb);
        hal.transact(code, data, reply, 0);
        reply.readException();
    }

    public static void main(String[] args) throws Exception {
        hal = (IBinder) Class.forName("android.os.ServiceManager")
            .getMethod("waitForService", String.class).invoke(null, HCI + "/default");
        Binder callbacks = new Binder() {
            @Override protected boolean onTransact(int code, Parcel data, Parcel reply, int flags) throws RemoteException {
                if (code > 5) return super.onTransact(code, data, reply, flags);
                data.enforceInterface(HCI + "Callbacks");
                if (code == 3) { System.err.println("initialized " + data.readInt()); return true; }
                int type = code == 1 ? 2 : code == 2 ? 4 : code == 4 ? 5 : 3;
                byte[] packet = data.createByteArray();
                try {
                    synchronized (out) { out.write(type); out.write(packet); out.flush(); }
                } catch (IOException e) { System.exit(1); }
                return true;
            }
        };
        callbacks.attachInterface(null, HCI + "Callbacks");
        Binder.class.getMethod("markVintfStability").invoke(callbacks);
        call(2, null, callbacks);
        DataInputStream in = new DataInputStream(new FileInputStream(FileDescriptor.in));
        try {
            while (true) {
                int type = in.readUnsignedByte();
                // command: opcode, length; ACL: handle, length16; SCO: handle, length; ISO: handle, length14
                byte[] head = new byte[type == 1 || type == 3 ? 3 : 4];
                in.readFully(head);
                int length = type == 1 || type == 3 ? head[2] & 0xff
                    : (head[2] & 0xff) | (head[3] & (type == 5 ? 0x3f : 0xff)) << 8;
                byte[] packet = new byte[head.length + length];
                System.arraycopy(head, 0, packet, 0, head.length);
                in.readFully(packet, head.length, length);
                call(type == 1 ? 4 : type == 2 ? 3 : type == 5 ? 5 : 6, packet, null);
            }
        } catch (EOFException e) {
            call(1, null, null); // close
        }
    }
}
