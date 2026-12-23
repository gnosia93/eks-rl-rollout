# Godot 4 헤드리스 물리/로직 벤치마크
#   godot --headless --fixed-fps 60 --script physics_bench.gd -- <bodies> <frames>
#   --fixed-fps 60 : 실제 시간과 무관하게 매 프레임을 1/60초로 간주하고 "최대한 빠르게" 진행
#                    → 걸린 wall-clock = 순수 CPU 연산 시간 (렌더링 없음)
# 측정 1) 물리: 강체 N개가 바닥으로 떨어져 쌓이는 씬을 F 프레임 시뮬레이션 (Jolt/Godot Physics)
# [주의] --script 모드에서는 프로젝트 없이 SceneTree 만 뜨기 때문에 물리 서버가 자동 활성화되지 않는다.
#        PhysicsServer3D.set_active(true) 를 호출하지 않으면 강체가 전혀 움직이지 않아 "너무 빠른" 가짜 결과가 나온다.
# 측정 2) 스크립트 로직: 엔티티 M개의 위치·체력·타깃 갱신 루프 (게임플레이 틱의 대리 지표)
extends SceneTree

var bodies := 1500
var frames := 600
var frame := 0
var t0 := 0

func _initialize():
	PhysicsServer3D.set_active(true)
	physics_frame.connect(_on_physics_frame)
	var args := OS.get_cmdline_user_args()
	if args.size() >= 2:
		bodies = int(args[0]); frames = int(args[1])
	var root3d := Node3D.new()
	get_root().add_child(root3d)
	var ground := StaticBody3D.new()
	var gs := CollisionShape3D.new(); var gb := BoxShape3D.new(); gb.size = Vector3(200, 1, 200)
	gs.shape = gb; ground.add_child(gs); root3d.add_child(ground)
	var rng := RandomNumberGenerator.new(); rng.seed = 42
	for i in bodies:
		var b := RigidBody3D.new()
		var cs := CollisionShape3D.new()
		if i % 2 == 0:
			var s := BoxShape3D.new(); s.size = Vector3.ONE; cs.shape = s
		else:
			var s2 := SphereShape3D.new(); s2.radius = 0.5; cs.shape = s2
		b.add_child(cs)
		b.position = Vector3(rng.randf_range(-15, 15), 2 + i * 0.05, rng.randf_range(-15, 15))
		root3d.add_child(b)
		last_body = b
	t0 = Time.get_ticks_usec()

var last_body: RigidBody3D

func _on_physics_frame():
	frame += 1
	if frame == frames:
		var phys := (Time.get_ticks_usec() - t0) / 1e6
		var logic := _logic_bench()
		# 검증용: 마지막 강체가 실제로 떨어졌는지(y 감소) 함께 출력
		print("RESULT physics_sec=%.4f logic_sec=%.4f bodies=%d frames=%d physics_fps=%.1f last_y=%.2f" % [phys, logic, bodies, frames, frames / phys, last_body.global_position.y])
		quit()

func _logic_bench() -> float:
	# 게임플레이 틱 대리 지표: 엔티티 5,000개 × 300틱 (이동, 거리 판정, 체력 갱신)
	var n := 5000
	var pos := PackedVector3Array(); pos.resize(n)
	var vel := PackedVector3Array(); vel.resize(n)
	var hp := PackedFloat32Array(); hp.resize(n)
	for i in n:
		pos[i] = Vector3(i % 100, 0, i / 100); vel[i] = Vector3(0.1, 0, 0.05); hp[i] = 100.0
	var t := Time.get_ticks_usec()
	for tick in 300:
		for i in n:
			var p := pos[i] + vel[i]
			if p.x > 100: p.x -= 100
			pos[i] = p
			var j := (i * 7 + tick) % n
			if p.distance_squared_to(pos[j]) < 4.0:
				hp[i] -= 0.5
	return (Time.get_ticks_usec() - t) / 1e6
