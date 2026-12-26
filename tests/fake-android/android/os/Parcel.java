package android.os;
import java.util.ArrayDeque;
public class Parcel {
    private final ArrayDeque<Object> in = new ArrayDeque<>();
    public static Parcel obtain() { return new Parcel(); }
    public void recycle() { }
    public void writeInterfaceToken(String s) { in.add(s); }
    public void writeStrongBinder(IBinder b) { in.add(b); }
    public void writeByteArray(byte[] b) { in.add(b); }
    public void writeInt(int i) { in.add(i); }
    public void enforceInterface(String s) { if (!s.equals(in.remove())) throw new SecurityException(s); }
    public void readException() { }
    public void writeNoException() { }
    public int readInt() { return (Integer) in.remove(); }
    public IBinder readStrongBinder() { return (IBinder) in.remove(); }
    public byte[] createByteArray() { return (byte[]) in.remove(); }
}
