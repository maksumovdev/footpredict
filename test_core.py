from core import points
for p, exp in [((2,1),10),((1,0),8),((3,1),6),((3,0),5),((2,2),1),((0,3),0)]:
    assert points(*p, 2, 1) == exp, (p, points(*p, 2, 1))
print("Ball qoidasi: OK")
