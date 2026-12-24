package android.os;
public class Parcel {
    public static Parcel obtain() { return null; }
    public void writeInterfaceToken(String s) {}
    public void writeStrongBinder(IBinder b) {}
    public void writeByteArray(byte[] b) {}
    public void writeNoException() {}
    public void enforceInterface(String s) {}
    public void readException() {}
    public int readInt() { return 0; }
    public byte[] createByteArray() { return null; }
}
