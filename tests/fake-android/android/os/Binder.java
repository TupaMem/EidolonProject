package android.os;
public class Binder implements IBinder {
    boolean vintf;
    public void attachInterface(IInterface owner, String descriptor) { }
    public final void markVintfStability() { vintf = true; }
    public void linkToDeath(DeathRecipient r, int flags) { }
    protected boolean onTransact(int code, Parcel data, Parcel reply, int flags) throws RemoteException { return false; }
    public boolean transact(int code, Parcel data, Parcel reply, int flags) throws RemoteException {
        return onTransact(code, data, reply, flags);
    }
}
