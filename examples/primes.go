package main

import "fmt"

const (
	BaseOffset = iota
	StepOne
	StepTwo
)

func isPrime(n int) int {
	if n < 2 {
		return 0
	}
	for d := 2; d*d <= n; d++ {
		if n%d == 0 {
			return 0
		}
	}
	return 1
}

func fibIter(n int) int {
	a, b := 0, 1
	for i := 0; i < n; i++ {
		a, b = b, a+b
	}
	return a
}

func main() int {
	count := 0
	for k := 2; k <= 20; k++ {
		if isPrime(k) == 1 {
			count++
		}
	}
	// count of primes <= 20 is 8; fibIter(9) = 34; StepTwo = 2 -> 44
	ans := count + fibIter(9) + StepTwo
	fmt.Println(ans)
	return ans
}
