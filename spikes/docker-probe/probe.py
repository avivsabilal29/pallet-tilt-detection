"""Minimal probe: enumerate GigE camera and grab one frame from inside a container."""
from pypylon import pylon

tl = pylon.TlFactory.GetInstance()
with tl.TransportLayer(pylon.BaslerGigEDeviceClass) as gige:
    infos = gige.EnumerateAllDevices()
print("devices:", [(i.ModelName, i.IpAddress, i.SerialNumber) for i in infos])
if infos:
    cam = pylon.InstantCamera(tl.CreateDevice(infos[0]))
    cam.Open()
    print("opened:", cam.DeviceInfo.ModelName, "interface:", cam.DeviceInfo.Interface)
    cam.StartGrabbing(1)
    with cam.RetrieveResult(5000, pylon.TimeoutHandling_ThrowException) as r:
        if r.GrabSucceeded():
            a = r.Array
            print("frame:", r.Width, "x", r.Height, a.dtype, "mean", round(float(a.mean()), 2))
        else:
            print("grab failed", r.ErrorCode, r.ErrorDescription)
    cam.StopGrabbing()
    cam.Close()
    cam.DestroyDevice()
