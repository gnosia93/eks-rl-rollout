// Bullet Physics C++ 벤치마크 (Unreal Chaos / Unity PhysX 같은 네이티브 물리 스텝의 대리 지표)
//   강체 N개(박스/구) 낙하·적층 씬을 고정 timestep 1/60s 로 F 스텝 시뮬레이션, 단일 스레드
#include <btBulletDynamicsCommon.h>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <vector>
int main(int argc, char** argv) {
  int n = argc > 1 ? atoi(argv[1]) : 3000, steps = argc > 2 ? atoi(argv[2]) : 600;
  btDefaultCollisionConfiguration cfg; btCollisionDispatcher disp(&cfg);
  btDbvtBroadphase bp; btSequentialImpulseConstraintSolver solver;
  btDiscreteDynamicsWorld world(&disp, &bp, &solver, &cfg);
  world.setGravity(btVector3(0, -9.8, 0));
  btBoxShape ground(btVector3(100, 0.5, 100)); btBoxShape box(btVector3(0.5, 0.5, 0.5)); btSphereShape sph(0.5);
  std::vector<btRigidBody*> bodies;
  { btDefaultMotionState* ms = new btDefaultMotionState(btTransform(btQuaternion(0,0,0,1), btVector3(0,-0.5,0)));
    auto* g = new btRigidBody(0, ms, &ground); world.addRigidBody(g); }
  srand(42);
  for (int i = 0; i < n; i++) {
    btCollisionShape* s = (i % 2) ? (btCollisionShape*)&sph : &box; btVector3 inertia; s->calculateLocalInertia(1, inertia);
    auto* ms = new btDefaultMotionState(btTransform(btQuaternion(0,0,0,1),
        btVector3((rand()%3000)/100.0-15, 2+i*0.05, (rand()%3000)/100.0-15)));
    auto* b = new btRigidBody(btRigidBody::btRigidBodyConstructionInfo(1, ms, s, inertia));
    world.addRigidBody(b); bodies.push_back(b);
  }
  auto t = std::chrono::steady_clock::now();
  for (int i = 0; i < steps; i++) world.stepSimulation(1.0/60, 1, 1.0/60);
  double sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t).count();
  printf("RESULT bullet_sec=%.4f bodies=%d steps=%d steps_per_sec=%.1f\n", sec, n, steps, steps/sec);
}
