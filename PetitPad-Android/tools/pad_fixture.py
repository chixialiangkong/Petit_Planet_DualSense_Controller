"""Input sequences for the disposable Android test AVD."""
def sequence(mixed=True, delay=12500, name="DualSense Wireless Controller"):
    buttons = [304,305,307,308,310,311,312,313,314,315,317,318]
    axes = [0,1,2,3,4,5,16,17]
    reg = dict(id=1,command="register",name=name,vid=1356,pid=3302,bus="bluetooth",
        configuration=[dict(type=100,data=[1,3]),dict(type=101,data=buttons),dict(type=103,data=axes)],
        abs_info=[dict(code=c,info=dict(value=128 if c in [0,1,3,4] else 0,minimum=0 if c<16 else -1,
            maximum=255 if c<16 else 1)) for c in axes])
    events = [reg,dict(id=1,command="delay",duration=delay)]
    def send(typ, code, value, ms=170):
        events.extend([dict(id=1,command='inject',events=[typ,code,value,0,0,0]),dict(id=1,command="delay",duration=ms)])
    send(3,1,0)
    send(3,0,255)
    send(1,304,1)
    if mixed:
        send(3,3,255,550)
        send(3,3,128)
    send(1,304,0)
    send(3,0,128)
    send(3,1,128)
    for b in [308,307,310,311,315]:
        send(1,b,1)
        send(1,b,0)
    for a in [16,17]:
        for v in [-1,1,0]: send(3,a,v)
    for a in [2,5]:
        send(3,a,255)
        send(3,a,0)
    send(3,1,255,900)
    if mixed: send(1,304,1,350)
    return events
